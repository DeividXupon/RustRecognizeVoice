"""Verify portable audio selection and explicit launch options."""

import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from xupon.adapters.audio.windows_host.paths import HOST_PATH, host_available
from xupon.bootstrap.cli import audio_pipeline, parse_args


class AudioSelectionTests(TestCase):
    def test_automatic_audio_checks_platform_and_installed_host(self) -> None:
        """Given a possible WASAPI executable,
        When automatic audio checks Windows, WSL, Linux and macOS,
        Then only Windows and WSL select an installed Windows host.

        Source: docs/engineering/frontend-worker.md#native-host-and-distribution
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / HOST_PATH
            target.parent.mkdir(parents=True)
            for present in (False, True):
                if present:
                    target.touch()
                    target.chmod(0o700)
                for os_name, release in (
                    ("darwin", "Darwin"),
                    ("linux", "6.6"),
                    ("linux", "6.6-microsoft-standard-WSL2"),
                    ("win32", "Windows"),
                ):
                    with (
                        self.subTest(present=present, os_name=os_name, release=release),
                        patch.object(sys, "platform", os_name),
                        patch.object(Path, "read_text", return_value=release),
                    ):
                        self.assertEqual(
                            host_available(root),
                            present and (os_name == "win32" or "microsoft" in release),
                        )

    def test_effective_pipeline_keeps_explicit_device_and_keyboard_modes(self) -> None:
        """Given automatic audio and explicit pipeline, input and output options,
        When the worker resolves its effective pipeline,
        Then it honors the options and keeps keyboard startup independent of audio.

        Source: docs/reference/controls.md#choose-a-run-mode
        """
        with patch("xupon.bootstrap.cli.host_available", return_value=False) as host:
            self.assertEqual(audio_pipeline(parse_args([])), "legacy")
            host.return_value = True
            self.assertEqual(audio_pipeline(parse_args([])), "streaming")
            for flags in (
                ["--text-only"],
                ["--pipeline", "legacy"],
                ["--device", "2"],
                ["--playback-backend", "pulse"],
            ):
                with self.subTest(flags=flags):
                    self.assertEqual(audio_pipeline(parse_args(flags)), "legacy")
            host.return_value = False
            self.assertEqual(
                audio_pipeline(parse_args(["--pipeline", "streaming"])), "streaming"
            )
