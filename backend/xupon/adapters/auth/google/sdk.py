"""Provision a verified Cloud SDK beside the installation's other runtime tools."""

import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx
from filelock import FileLock

from xupon.features.dashboard.settings import InputError
from xupon.storage.provider_details import ProviderFailure, read_sync_error_response

# Keep each published digest tied to its full versioned filename.
# https://github.com/Homebrew/homebrew-cask/blob/0e8433d9d5a0fd5fdf1670ec0bcb9c7518b84bcf/Casks/g/gcloud-cli.rb
# https://docs.cloud.google.com/sdk/docs/downloads-versioned-archives
VERSION = "594.0.1"
ARCHIVES = {
    ("Linux", "x86_64"): (
        f"google-cloud-cli-{VERSION}-linux-x86_64.tar.gz",
        "8fc798fd0638428551f80277a568112d08afcf9cafd967d1cf39ae0918df2a1d",
    ),
    ("Linux", "aarch64"): (
        f"google-cloud-cli-{VERSION}-linux-arm.tar.gz",
        "ab9d36381e5e1de6efb4969ffa71d5c9b4765b7d4a534542dcb0360c062fbbe6",
    ),
    ("Linux", "x86"): (
        f"google-cloud-cli-{VERSION}-linux-x86.tar.gz",
        "099e65693ebeaed062e4f78f856d2a83a3c8a70d4f8f5b5cc3dfacd3ad0f5e2a",
    ),
    ("Darwin", "x86_64"): (
        f"google-cloud-cli-{VERSION}-darwin-x86_64.tar.gz",
        "2ff5c9cf457c0a7ec9edc830cf56a31c99dac8cda7ecaf77e9562fbb53f8ec22",
    ),
    ("Darwin", "aarch64"): (
        f"google-cloud-cli-{VERSION}-darwin-arm.tar.gz",
        "2e51f02d41d0d5f405e64f4db55f75dbc71de0c92ee4172c67a3d418427775a1",
    ),
    ("Windows", "x86_64"): (
        f"google-cloud-sdk-{VERSION}-windows-x86_64-bundled-python.zip",
        "9612ee5a32a13e917fda84a0dce8028264c3fec1e8ca2738d1d43c312c675332",
    ),
    ("Windows", "x86"): (
        f"google-cloud-sdk-{VERSION}-windows-x86-bundled-python.zip",
        "8bd7f2c1a525483c694fda6c5c5c7b21a3b348ed8942505ed8d406bcb6c7023f",
    ),
}
ARCH_ALIASES = {"amd64": "x86_64", "arm64": "aarch64", "i386": "x86", "i686": "x86"}
# Allow several minutes on a slow connection and cap the download above the largest release file.
DOWNLOAD_SECONDS = 300
DOWNLOAD_BYTES = 128 * 1024 * 1024


def platform_archive() -> tuple[str, str] | None:
    """Select the archive for the OS and CPU running Xupon, including Linux under WSL."""
    system, machine = platform.system(), platform.machine().lower()
    architecture = ARCH_ALIASES.get(machine, machine)
    if system == "Windows" and architecture == "aarch64":
        # 32-bit x86 emulation is available on both Windows 10 and 11 on Arm.
        architecture = "x86"
    archive = ARCHIVES.get((system, architecture))
    if archive and (archive[0].endswith(".zip") or hasattr(tarfile, "data_filter")):
        return archive
    return None


def _download(path: Path, filename: str, expected: str) -> None:
    """Write the archive within the time and byte limits and verify its published digest."""
    url = f"https://dl.google.com/dl/cloudsdk/channels/rapid/downloads/{filename}"
    deadline = time.monotonic() + DOWNLOAD_SECONDS
    digest = hashlib.sha256()
    size = 0
    with httpx.stream("GET", url, timeout=20) as response, path.open("wb") as output:
        if not response.is_success:
            raise ProviderFailure(
                {"reason": "http_error", **read_sync_error_response(response)}
            )
        for chunk in response.iter_bytes(chunk_size=64 * 1024):
            if time.monotonic() > deadline:
                raise TimeoutError("Cloud SDK download exceeded its time limit")
            size += len(chunk)
            if size > DOWNLOAD_BYTES:
                raise ProviderFailure({"reason": "google_sdk_archive_too_large"})
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ProviderFailure({"reason": "google_sdk_checksum_mismatch"})


class GoogleSdk:
    """Reuse a system SDK or manage one background installation for the dashboard."""

    def __init__(self, root: Path) -> None:
        """Locate the versioned SDK without modifying the system PATH."""
        windows = platform.system() == "Windows"
        # A Windows checkout can also be used by WSL, which needs the Linux archive.
        self.directory = (
            root
            / ".runtime/google-cloud-cli"
            / (f"{VERSION}-windows" if windows else VERSION)
        )
        sdk = self.directory / "google-cloud-sdk"
        self.executable = sdk / (
            "platform/bundledpython/python.exe" if windows else "bin/gcloud"
        )
        self.entry_point = sdk / "lib/gcloud.py" if windows else None
        self.job: threading.Thread | None = None
        self.failed = False

    def lookup(self) -> str | None:
        """Prefer a preinstalled CLI, then the launcher from a completed download."""
        return shutil.which("gcloud") or self._managed_launcher(self.directory)

    def invocation(self) -> tuple[list[str], dict[str, str]] | None:
        """Return the CLI command prefix and any interpreter override for this installation."""
        executable = self.lookup()
        if executable is None:
            return None
        if executable != str(self.executable):
            return [executable], {}
        if self.entry_point is not None:
            # Invoke the bundled interpreter directly so callers own the child process.
            return [executable, "-E", "-S", str(self.entry_point)], {}
        return [executable], {"CLOUDSDK_PYTHON": sys.executable}

    def _managed_launcher(self, directory: Path) -> str | None:
        """Find the executable and any required script, even in the staging directory."""
        executable = directory / self.executable.relative_to(self.directory)
        if self.entry_point is not None:
            entry_point = directory / self.entry_point.relative_to(self.directory)
            return (
                str(executable)
                if executable.is_file() and entry_point.is_file()
                else None
            )
        return shutil.which(str(executable))

    def status(self) -> str:
        """Report progress without starting a download or joining the installer."""
        if self.lookup():
            return "ready"
        if self.job and self.job.is_alive():
            return "installing"
        return "failed" if self.failed else "idle"

    def start(self, consent: object, on_failure: Callable[[Exception], None]) -> str:
        """Accept an explicit confirmation from the serialized dashboard dispatcher."""
        if consent != "yes":
            raise InputError("invalid_settings")
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            raise InputError("locked")
        state = self.status()
        if state in ("ready", "installing"):
            return state
        archive = platform_archive()
        if archive is None:
            raise InputError("google_unavailable")
        self.failed = False
        self.job = threading.Thread(
            target=self._install, args=(*archive, on_failure), daemon=True
        )
        self.job.start()
        return self.status()

    def _install(
        self, filename: str, expected: str, on_failure: Callable[[Exception], None]
    ) -> None:
        """Stage the SDK privately and publish the complete directory in one rename."""
        try:
            self.directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with FileLock(f"{self.directory}.lock", timeout=0):
                if self.lookup():
                    return
                with tempfile.TemporaryDirectory(dir=self.directory.parent) as stage:
                    staged = Path(stage)
                    archive = staged / filename
                    installation = staged / "install"
                    installation.mkdir(mode=0o700)
                    _download(archive, filename, expected)
                    if filename.endswith(".zip"):
                        with zipfile.ZipFile(archive) as zip_package:
                            zip_package.extractall(installation)
                    else:
                        with tarfile.open(archive, "r:gz") as tar_package:
                            tar_package.extractall(installation, filter="data")
                    if self._managed_launcher(installation) is None:
                        raise ProviderFailure(
                            {"reason": "google_sdk_executable_missing"}
                        )
                    installation.rename(self.directory)
        except (
            OSError,
            EOFError,
            tarfile.TarError,
            zipfile.BadZipFile,
            httpx.HTTPError,
            ProviderFailure,
        ) as error:
            self.failed = True
            on_failure(error)
