"""Build or transfer a release while retaining its source revision and binary digest."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from benchkit.catalog import digest


def git(tree: Path, *args: str) -> str:
    """Read source metadata on the build host. The measured board can run without Git."""
    return subprocess.check_output(["git", *args], cwd=tree, text=True).strip()


@dataclass(frozen=True)
class Build:
    """Bind an executable to the exact source and working-tree state used to produce it."""

    binary: Path
    commit: str
    dirty: bool
    sha256: str

    @classmethod
    def from_tree(cls, tree: Path, binary: Path) -> Build:
        """Capture the source identity and executable checksum after compilation."""
        return cls(
            binary,
            git(tree, "rev-parse", "HEAD"),
            bool(git(tree, "status", "--porcelain")),
            digest(binary),
        )

    @classmethod
    def read(cls, path: Path) -> Build:
        """Resolve the executable relative to its manifest and validate the provenance fields."""
        value = json.loads(path.read_text())
        if (
            not isinstance(value, dict)
            or type(value.get("dirty")) is not bool
            or not isinstance(value.get("binary"), str)
            or not re.fullmatch(
                r"[a-f0-9]{40}|[a-f0-9]{64}", str(value.get("revision"))
            )
            or not re.fullmatch(r"[a-f0-9]{64}", str(value.get("sha256")))
        ):
            raise ValueError("Malformed release manifest")
        return cls(
            (path.parent / value["binary"]).resolve(strict=True),
            value["revision"],
            value["dirty"],
            value["sha256"],
        )

    def write(self, path: Path, executable: str) -> None:
        """Publish the manifest atomically after the executable is present."""
        path.parent.mkdir(exist_ok=True, parents=True)
        temp = path.with_suffix(f".{os.getpid()}.tmp")
        temp.write_text(
            json.dumps(
                {
                    "binary": executable,
                    "revision": self.commit,
                    "dirty": self.dirty,
                    "sha256": self.sha256,
                }
            )
            + "\n"
        )
        temp.replace(path)

    def verify(self) -> None:
        """Reject a different executable before attributing a result to this build."""
        if digest(self.binary) != self.sha256:
            raise ValueError("Executable differs from its release manifest")

    def export(self, directory: Path) -> Path:
        """Copy an executable and a relative manifest for an offline target without Cargo."""
        directory.mkdir(parents=True, exist_ok=True)
        out = directory / "xupon"
        if self.binary.resolve() != out.resolve():
            temp = directory / f"xupon.{os.getpid()}.tmp"
            shutil.copy2(self.binary, temp)
            temp.replace(out)
        path = directory / "release.json"
        self.write(path, out.name)
        return path


def release(tree: Path, *, prebuilt: bool, target: str = "") -> Build:
    """Use a saved clean build after reboot, or compile the release outside the timing window."""
    record = tree / ".runtime/bench-release.json"
    if prebuilt:
        saved = Build.read(record)
        if (
            saved.dirty
            or saved.commit != git(tree, "rev-parse", "HEAD")
            or git(tree, "status", "--porcelain")
        ):
            raise ValueError(
                "Post-reboot measurements need the clean revision prepared before reboot"
            )
        return saved
    args = [
        "cargo",
        "build",
        "--release",
        "--locked",
        "--bin",
        "xupon",
        "--message-format=json-render-diagnostics",
    ]
    if target:
        args.extend(["--target", target])
    result = subprocess.run(args, cwd=tree, capture_output=True, text=True)
    if result.returncode:
        raise ValueError("Release build failed: " + result.stderr[-1500:])
    for line in result.stdout.splitlines():
        row = json.loads(line)
        if (
            row.get("reason") == "compiler-artifact"
            and row["target"]["name"] == "xupon"
            and row["executable"]
        ):
            build = Build.from_tree(tree, Path(row["executable"]).resolve(strict=True))
            if not target:
                build.write(record, str(build.binary))
            return build
    raise ValueError("Cargo returned no release executable")
