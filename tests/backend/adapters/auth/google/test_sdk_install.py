"""Exercise dashboard SDK provisioning with an in-memory substitute for Google."""

import hashlib
import io
import os
import tarfile
import unittest
import zipfile
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.auth.google.login import GoogleLogin
from xupon.adapters.auth.google.sdk import VERSION, platform_archive
from xupon.features.dashboard.settings import InputError


class SdkInstallTests(unittest.TestCase):
    """Verify consent, archive integrity and reuse at the adapter boundary."""

    @unittest.skipIf(os.name == "nt", "Exercises the Unix shell launcher")
    def test_sdk_requires_consent_and_retries_a_bad_archive(self) -> None:
        """Given a fresh installation with no CLI and a synthetic SDK archive,
        When login is requested and an approved download fails its digest check,
        Then the SDK stays absent until a new approval installs a verified archive.
        A subsequent approval reuses the installed SDK, which can start authorization.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        buffer = io.BytesIO()
        contents = (
            b'#!/bin/sh\nprintf "%s\\n" "https://accounts.google.com/o/oauth2/auth?fixture"\n'
            b"read -r code\n"
        )
        with tarfile.open(fileobj=buffer, mode="w:gz") as package:
            executable = tarfile.TarInfo("google-cloud-sdk/bin/gcloud")
            executable.mode = 0o755
            executable.size = len(contents)
            package.addfile(executable, io.BytesIO(contents))
        archive = buffer.getvalue()
        good_response = httpx.Response(200, content=archive)
        bad_response = httpx.Response(200, content=b"unexpected archive")
        failure = Mock()
        with (
            TemporaryDirectory() as directory,
            patch.dict(os.environ, {"PATH": ""}, clear=True),
            patch(
                "xupon.adapters.auth.google.sdk.platform_archive",
                return_value=("fixture.tar.gz", hashlib.sha256(archive).hexdigest()),
            ),
            patch(
                "xupon.adapters.auth.google.login.platform_archive", return_value=True
            ),
            patch(
                "xupon.adapters.auth.google.sdk.httpx.stream",
                side_effect=[nullcontext(bad_response), nullcontext(good_response)],
            ) as download,
        ):
            root = Path(directory)
            login = GoogleLogin(root)
            with self.assertRaisesRegex(InputError, "google_install_required"):
                login.start()
            with self.assertRaisesRegex(InputError, "invalid_settings"):
                login.sdk.start(None, failure)
            self.assertEqual(login.sdk.status(), "idle")
            self.assertFalse((root / ".runtime").exists())
            download.assert_not_called()

            login.sdk.start("yes", failure)
            assert login.sdk.job is not None
            login.sdk.job.join(timeout=5)
            self.assertEqual(login.sdk.status(), "failed")
            self.assertEqual(
                str(failure.call_args.args[0]), "google_sdk_checksum_mismatch"
            )
            self.assertFalse(login.sdk.executable.exists())

            login.sdk.start("yes", failure)
            assert login.sdk.job is not None
            login.sdk.job.join(timeout=5)
            self.assertEqual(login.sdk.status(), "ready")
            self.assertEqual(login.sdk.executable.read_bytes(), contents)
            self.assertEqual(login.sdk.start("yes", failure), "ready")
            self.assertEqual(download.call_count, 2)
            try:
                self.assertEqual(
                    login.start()["url"],
                    "https://accounts.google.com/o/oauth2/auth?fixture",
                )
            finally:
                login.close()

    def test_windows_sdk_installs_zip_and_starts_with_bundled_python(self) -> None:
        """Given Windows and a verified ZIP containing its bundled Python and CLI,
        When the authorized background installation completes and login starts,
        Then the CLI uses that interpreter and the dashboard receives Google's URL.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as package:
            package.writestr("google-cloud-sdk/platform/bundledpython/python.exe", b"")
            package.writestr("google-cloud-sdk/lib/gcloud.py", b"")
        archive = buffer.getvalue()
        process = Mock()
        url = "https://accounts.google.com/o/oauth2/auth?fixture"
        process.stdout = io.StringIO(url + "\n")
        filename = f"google-cloud-sdk-{VERSION}-windows-x86_64-bundled-python.zip"
        with (
            TemporaryDirectory() as directory,
            patch.dict(os.environ, {}, clear=True),
            patch(
                "xupon.adapters.auth.google.sdk.platform.system", return_value="Windows"
            ),
            patch("xupon.adapters.auth.google.sdk.shutil.which", return_value=None),
            patch(
                "xupon.adapters.auth.google.sdk.platform_archive",
                return_value=(filename, hashlib.sha256(archive).hexdigest()),
            ),
            patch(
                "xupon.adapters.auth.google.sdk.httpx.stream",
                return_value=nullcontext(httpx.Response(200, content=archive)),
            ) as download,
            patch(
                "xupon.adapters.auth.google.login.subprocess.Popen",
                return_value=process,
            ) as launch,
        ):
            login = GoogleLogin(Path(directory))
            failure = Mock()
            login.sdk.start("yes", failure)
            assert login.sdk.job is not None
            login.sdk.job.join(timeout=5)
            failure.assert_not_called()
            self.assertEqual(login.sdk.status(), "ready")
            self.assertTrue(download.call_args.args[1].endswith("/" + filename))
            try:
                self.assertEqual(login.start()["url"], url)
                self.assertEqual(
                    launch.call_args.args[0][:4],
                    [str(login.sdk.executable), "-E", "-S", str(login.sdk.entry_point)],
                )
            finally:
                login.close()

    def test_sdk_selects_archive_for_host(self) -> None:
        """Given a supported host or a system without a Google release,
        When the dashboard resolves a package,
        Then the filename matches the host or automatic installation is unavailable.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        for system, cpu, filename in (
            ("Windows", "AMD64", "windows-x86_64-bundled-python.zip"),
            ("Windows", "ARM64", "windows-x86-bundled-python.zip"),
            ("Windows", "x86", "windows-x86-bundled-python.zip"),
            ("Linux", "x86_64", "linux-x86_64.tar.gz"),
            ("Linux", "arm64", "linux-arm.tar.gz"),
            ("Linux", "i686", "linux-x86.tar.gz"),
            ("Darwin", "arm64", "darwin-arm.tar.gz"),
            ("Darwin", "x86_64", "darwin-x86_64.tar.gz"),
            ("FreeBSD", "amd64", None),
        ):
            with (
                self.subTest(system=system, cpu=cpu),
                patch(
                    "xupon.adapters.auth.google.sdk.platform.system",
                    return_value=system,
                ),
                patch(
                    "xupon.adapters.auth.google.sdk.platform.machine", return_value=cpu
                ),
            ):
                archive = platform_archive()
                if filename is None:
                    self.assertIsNone(archive)
                else:
                    assert archive is not None
                    self.assertTrue(archive[0].endswith(filename))
