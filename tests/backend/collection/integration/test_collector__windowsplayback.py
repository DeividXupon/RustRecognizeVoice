"""Behavior tests for collector."""

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import numpy as np
from xupon.training.collector import (
    Dataset,
    WindowsPlayback,
    play,
    resolve_playback_backend,
)
from xupon.voice_interaction.speech_output.playback import (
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
        """Given a synthetic Windows sample player,
        When a named output is selected,
        Then the native player receives the selection and confirms startup.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L234-L241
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
        """Given a synthetic Windows sample player,
        When the configured endpoint is invalid,
        Then the selection error is explicit and no other endpoint is used.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L243-L255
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
        """Given a synthetic Windows sample player,
        When standard input closes,
        Then ongoing playback can still finish.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L257-L265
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
        """Given a synthetic Windows sample player,
        When the user stops playback,
        Then the native player receives stop and exits.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L267-L275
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
        """Given a synthetic Windows sample player,
        When the process misses its start acknowledgement,
        Then playback reports an error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L277-L279
        """
        with self.assertRaisesRegex(RuntimeError, "sem confirmar|sem iniciar"):
            self.start("pass")

    def test_native_failure_is_reported_before_indicating_playback(self) -> None:
        """Given a synthetic Windows sample player,
        When the native player fails before startup,
        Then the UI receives failure before any playing indication.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L281-L283
        """
        with self.assertRaisesRegex(RuntimeError, "audio unavailable"):
            self.start("emit('error','audio unavailable')\nsys.exit(1)")

    def test_wsl_defaults_to_windows_and_explicit_pulse_is_respected(self) -> None:
        """Given a synthetic Windows sample player,
        When WSL uses defaults or explicitly requests PulseAudio,
        Then the default selects Windows and the explicit choice uses PulseAudio.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L285-L291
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
        ):
            self.assertEqual(resolve_playback_backend("auto"), "windows")
            self.assertEqual(resolve_playback_backend("pulse"), "pulse")
        with patch(
            "xupon.voice_interaction.speech_output.playback.Path.is_file",
            return_value=False,
        ):
            self.assertEqual(resolve_playback_backend("auto"), "system")

    def test_windows_receives_original_wave_without_loading_linux_audio(self) -> None:
        """Given a synthetic Windows sample player,
        When a WAV is sent to the Windows player,
        Then the original file is passed through without Linux audio dependencies.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L293-L306
        """
        with tempfile.TemporaryDirectory() as folder:
            dataset = Dataset(folder)
            try:
                name = dataset.save(np.zeros(16000, dtype=np.int16))
                path = dataset.directory / name
                original = path.read_bytes()
                with (
                    patch.dict(sys.modules, {"sounddevice": None}),
                    patch("xupon.training.collector.WindowsPlayback") as native,
                ):
                    result = play(dataset, name, "windows")
                    native.assert_called_once_with(path, 1.0)
                    self.assertIs(result, native.return_value)
                self.assertEqual(path.read_bytes(), original)
            finally:
                dataset.close()

    def test_auto_falls_back_with_visible_warning_when_windows_fails(self) -> None:
        """Given a synthetic Windows sample player,
        When automatic Windows output fails,
        Then the fallback reports a visible warning.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L308-L326
        """
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as folder:
            dataset = Dataset(folder)
            try:
                name = dataset.save(np.zeros(16000, dtype=np.int16))
                sd = Mock()
                sd.query_devices.return_value = {"default_samplerate": 16000}
                with (
                    patch(
                        "xupon.training.collector.resolve_playback_backend",
                        return_value="windows",
                    ),
                    patch(
                        "xupon.training.collector.WindowsPlayback",
                        side_effect=RuntimeError("native failed"),
                    ),
                    patch.dict(sys.modules, {"sounddevice": sd}),
                    patch("xupon.training.collector.Playback") as pulse,
                ):
                    player = play(dataset, name, "auto")
                    self.assertIs(player, pulse.return_value)
                    self.assertIn("Windows indisponível", player.warning)
                    self.assertTrue(pulse.call_args.kwargs["force_pulse"])
                    with self.assertRaisesRegex(RuntimeError, "native failed"):
                        play(dataset, name, "windows")
            finally:
                dataset.close()
