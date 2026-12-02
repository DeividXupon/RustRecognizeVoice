"""Verify output selection and playback acknowledgements for the Windows player."""

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from xupon.voice_interaction.speech_output.playback import (
    WindowsPlayback,
    resolve_playback_backend,
    PlaybackError,
    windows_output_device,
)
import base64
import json
import re
import subprocess
import sys


class WindowsPlaybackTests(unittest.TestCase):
    def start(self, source, device=None):
        real_popen = subprocess.Popen
        windows_path = (
            "\\\\wsl.localhost\\Ubuntu\\pasta com espaços\\voz ' $() 中文.wav"
        )

        def spawn(command, **kwargs):
            script = base64.b64decode(command[-1]).decode("utf-16-le")
            encoded = re.search(r"FromBase64String\('([^']+)'\)", script)[1]
            config = json.loads(base64.b64decode(encoded).decode())
            self.assertEqual(config["path"], windows_path)
            self.assertEqual(config["device"], device)
            self.assertNotIn(windows_path, script)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            prefix = "import sys,json,time; from pathlib import Path; cfg=json.loads(sys.argv[1]); emit=lambda event,message: print(json.dumps(dict(event=event,message=message)),flush=True)\n"
            return real_popen(
                [sys.executable, "-c", prefix + source, json.dumps(config)], **kwargs
            )

        def translated(command, **kwargs):
            value = windows_path if command[-1].endswith("sample.wav") else command[-1]
            return subprocess.CompletedProcess([], 0, value + "\n")

        with (
            patch(
                "xupon.voice_interaction.speech_output.playback.windows_output_device",
                return_value=device,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.shutil.which",
                return_value="powershell.exe",
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.Path.is_file",
                return_value=True,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.subprocess.run",
                side_effect=translated,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.subprocess.Popen",
                side_effect=spawn,
            ),
        ):
            return WindowsPlayback(Path("sample.wav"), 1.0)

    def test_selected_output_reaches_native_player_and_is_confirmed(self) -> None:
        """Given a synthetic Windows player,
        When a named output is selected,
        Then the native player receives the selection and confirms startup.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        player = self.start(
            "assert cfg['device']=='headset-endpoint'\nemit('started','Logitech PRO X')\ntime.sleep(.05)\nemit('finished','done')",
            device="headset-endpoint",
        )
        try:
            self.assertEqual(player.label, "Windows · Logitech PRO X")
            self.assertTrue(player.done.wait(timeout=2))
            self.assertIsNone(player.completion_error())
        finally:
            player.stop()

    def test_output_configuration_is_explicit_and_invalid_settings_do_not_select_another_device(
        self,
    ) -> None:
        """Given a synthetic Windows player,
        When the configured endpoint is invalid,
        Then the selection error is explicit and no other endpoint is used.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        import json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audio.json"
            self.assertIsNone(windows_output_device(path))
            for value in (None, "headset-endpoint"):
                path.write_text(json.dumps({"windows_output_device": value}))
                self.assertEqual(windows_output_device(path), value)
            for content in (
                '{"windows_output_device": 42}',
                '{"windows_output_device": ""}',
                "[]",
                "{broken",
            ):
                path.write_text(content)
                with self.assertRaises(PlaybackError):
                    windows_output_device(path)

    def test_closed_standard_input_does_not_cancel_playback(self) -> None:
        """Given a synthetic Windows player,
        When standard input closes,
        Then ongoing playback can still finish.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        player = self.start(
            "assert sys.stdin.read()==''\nemit('started','Test Speaker')\ntime.sleep(.15)\nemit('finished','done')"
        )
        try:
            self.assertTrue(player.ready.is_set())
            self.assertTrue(player.done.wait(timeout=2))
            self.assertIsNone(player.completion_error())
            self.assertFalse(player.active)
        finally:
            player.stop()

    def test_stop_is_sent_to_native_player_and_process_exits(self) -> None:
        """Given a synthetic Windows player,
        When the user stops playback,
        Then the native player receives stop and exits.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        player = self.start(
            "emit('started','Test Speaker')\nwhile not Path(cfg['cancel']).exists(): time.sleep(.01)\nemit('cancelled','stopped')"
        )
        self.assertTrue(player.active)
        player.stop()
        self.assertFalse(player.active)
        self.assertFalse(player.thread.is_alive())
        self.assertEqual(player.process.returncode, 0)
        self.assertFalse(Path(player.directory.name).exists())
        player.stop()

    def test_missing_start_confirmation_is_an_error(self) -> None:
        """Given a synthetic Windows player,
        When the process misses its start acknowledgement,
        Then playback reports an error.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        with self.assertRaisesRegex(RuntimeError, "sem confirmar|sem iniciar"):
            self.start("pass")

    def test_native_failure_is_reported_before_indicating_playback(self) -> None:
        """Given a synthetic Windows player,
        When the native player fails before startup,
        Then the UI receives failure before any playing indication.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        with self.assertRaisesRegex(RuntimeError, "audio unavailable"):
            self.start("emit('error','audio unavailable')\nsys.exit(1)")

    def test_wsl_defaults_to_windows_and_explicit_pulse_is_respected(self) -> None:
        """Given a WSL installation with possible Windows playback support,
        When the audio backend is selected,
        Then automatic mode uses the installed player or the system default and honors PulseAudio.

        Source: docs/engineering/voice-interaction.md#legacy-playback
        """
        with (
            patch(
                "xupon.voice_interaction.speech_output.playback.Path.is_file",
                return_value=True,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.Path.read_text",
                return_value="6.6-microsoft-standard-WSL2",
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.shutil.which",
                return_value="/fixture/powershell.exe",
            ) as executable,
        ):
            self.assertEqual(resolve_playback_backend("auto"), "windows")
            executable.return_value = None
            self.assertEqual(resolve_playback_backend("auto"), "system")
            self.assertEqual(resolve_playback_backend("pulse"), "pulse")
        with patch(
            "xupon.voice_interaction.speech_output.playback.Path.is_file",
            return_value=False,
        ):
            self.assertEqual(resolve_playback_backend("auto"), "system")
