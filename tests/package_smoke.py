#!/usr/bin/env python3
"""Exercise the packaged CLI and worker outside the source tree using synthetic audio devices."""

import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.support.terminal import Terminal, household  # noqa: E402


def interactive(
    args: list[str], env: dict[str, str], expected: bytes, *, dashboard: bool = False
) -> None:
    """Drive one packaged entry point and preserve its final screen if it fails."""
    reports = Path(os.environ.get("XUPON_TEST_REPORT", ROOT / "logs/tests"))
    with Terminal(args, env, reports / "package_smoke") as term:
        if dashboard:
            term.key(b"\t")
        term.shows(expected.decode())
        term.quit()


def main() -> None:
    """Run the packaged launcher against an isolated synthetic household and verify its normal startup path."""
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="xupon-package-") as directory:
        root = Path(directory)
        env = household(root)
        interpreter = ["--python", sys.executable]
        for flags in (["--pipeline", "streaming"], ["--pipeline", "legacy"]):
            result = subprocess.run(
                [binary, *interpreter, "--list-devices", *flags],
                env=env,
                cwd=root,
                check=True,
                capture_output=True,
                timeout=20,
            )
            assert b"FixtureMic" in result.stdout
        interactive(
            [binary, "--demo", "--python", str(root / "missing-python")], env, b"Demo"
        )
        for flags, indicator in (
            (["--pipeline", "streaming"], b"FixtureSpeaker"),
            (["--device", "0"], b"SecondaryMic"),
        ):
            interactive(
                [binary, *interpreter, "--no-transcription", *flags], env, indicator
            )
        (root / ".runtime/audio-host/xupon-audio-host.exe").unlink()
        devices = subprocess.run(
            [binary, *interpreter, "--list-devices"],
            env=env,
            cwd=root,
            check=True,
            capture_output=True,
            timeout=20,
        ).stdout
        assert b"* 1: FixtureMic" in devices
        assert b"  0: SecondaryMic" in devices
        assert b"FixtureOutput" in devices
        interactive(
            [binary, *interpreter, "--eyes", "--no-transcription"],
            env,
            b"FixtureMic",
            dashboard=True,
        )
        with sqlite3.connect(root / "data/xupon.sqlite3") as conn:
            assert conn.execute(
                "SELECT mode FROM assistant_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone() == ("legacy",)
        (root / ".env").write_text(
            "XUPON_UI_LANGUAGE=pt-BR\nXUPON_SPEECH_LANGUAGE=pt-BR\n"
        )
        interactive(
            [binary, "--demo", "--python", str(root / "missing-python")],
            env,
            "microfone".encode(),
        )
        with sqlite3.connect(root / "data/xupon.sqlite3") as conn:
            conn.execute("PRAGMA user_version = 90")
        interactive(
            [binary, *interpreter],
            env,
            "Banco no formato 90. Este Xupon aceita até o 6.".encode(),
        )
        assert not list((root / ".runtime/worker").iterdir()), (
            "A worker snapshot survived process shutdown"
        )
        print(
            "Packaged WASAPI, system-default audio, device listing and bilingual demo passed."
        )


if __name__ == "__main__":
    main()
