import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path
import wave

import numpy as np

from xupon.training.collector import Dataset, Playback, WindowsPlayback, TARGET, play, resolve_playback_backend
from xupon.voice_interaction.capture.frames import AudioFrames
from xupon.voice_interaction.speech_output.playback import PlaybackError, windows_output_device


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data = Dataset(self.temp.name)
        self.audio = (np.sin(np.arange(16000) * 2 * np.pi * 440 / 16000) * 4000).astype(np.int16)

    def tearDown(self):
        self.data.close()
        self.temp.cleanup()

    def test_only_one_delete_survives_restart_and_new_save_rearms(self):
        first = self.data.save(self.audio)
        second = self.data.save(self.audio)
        self.assertEqual(len(self.data.samples()), 2)
        self.assertEqual(self.data.undo_name(), second)
        np.testing.assert_array_equal(self.data.read(second), self.audio)
        self.assertEqual(self.data.delete_last(), second)
        self.assertIsNone(self.data.undo_name())
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.data.close()
        self.data = Dataset(self.temp.name)
        self.assertEqual([item["name"] for item in self.data.samples()], [first])
        with self.assertRaises(ValueError):
            self.data.delete_last()
        third = self.data.save(self.audio)
        self.assertEqual(self.data.delete_last(), third)
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.assertTrue((Path(self.temp.name) / first).is_file())

    def test_selected_deletions_are_repeatable_and_preserve_last_delete_rule(self):
        first, second, third = [self.data.save(self.audio) for _ in range(3)]
        self.assertEqual(self.data.delete_sample(first), first)
        self.assertEqual(self.data.undo_name(), third)
        self.data.delete_sample(third)
        self.assertIsNone(self.data.undo_name())
        self.data.close()
        self.data = Dataset(self.temp.name)
        with self.assertRaises(ValueError):
            self.data.delete_last()
        self.assertEqual(self.data.delete_sample(second), second)
        self.assertEqual(self.data.samples(), [])

    def test_selected_delete_rejects_paths_symlinks_and_missing_names(self):
        name = self.data.save(self.audio)
        link = Path(self.temp.name) / 'link.wav'
        link.symlink_to(Path(self.temp.name) / name)
        for invalid in ('../outside.wav', str(Path(self.temp.name) / name), 'link.wav', 'missing.wav', None, {}):
            with self.subTest(name=invalid), self.assertRaises(ValueError):
                self.data.delete_sample(invalid)
        self.assertTrue((Path(self.temp.name) / name).is_file())
        self.assertEqual(self.data.undo_name(), name)

    def test_selected_delete_failure_preserves_sample_and_undo(self):
        name = self.data.save(self.audio)
        original = Path.unlink
        def fail_sample(path, *args, **kwargs):
            if path.name == name:
                raise PermissionError('read only')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'unlink', fail_sample), self.assertRaises(PermissionError):
            self.data.delete_sample(name)
        self.assertEqual(self.data.undo_name(), name)
        self.assertEqual([item['name'] for item in self.data.samples()], [name])

    def test_invalid_sample_does_not_replace_previous_or_rearm_delete(self):
        self.data.save(self.audio)
        self.data.delete_last()
        with self.assertRaises(ValueError):
            self.data.save(self.audio[:100])
        with self.assertRaises(ValueError):
            self.data.save(self.audio.astype(np.float32))
        self.assertIsNone(self.data.undo_name())
        self.assertEqual(self.data.samples(), [])
        self.assertEqual(list(Path(self.temp.name).glob("*.part")), [])

    def test_wave_format_goal_and_unsafe_playback_paths(self):
        name = self.data.save(self.audio)
        with wave.open(str(Path(self.temp.name) / name)) as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getsampwidth()), (1, 16000, 2))
            self.assertEqual(wav.getnframes(), 16000)
        for index in range(TARGET - 1):
            with wave.open(str(Path(self.temp.name) / f"existing_{index:03}.wav"), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(self.audio.tobytes())
        self.assertEqual(len(self.data.samples()), TARGET)
        with self.assertRaisesRegex(ValueError, "Meta"):
            self.data.save(self.audio)
        with self.assertRaises(ValueError):
            self.data.read("../outside.wav")
        with self.assertRaises(ValueError):
            self.data.read("/tmp/outside.wav")

    def test_second_session_cannot_modify_the_same_collection(self):
        with self.assertRaisesRegex(RuntimeError, "outro coletor"):
            Dataset(self.temp.name)

    def test_failed_metadata_commit_does_not_publish_an_untracked_sample(self):
        self.data.save(self.audio)
        original = self.data.undo_name()
        from unittest.mock import patch
        with patch.object(self.data, "_state", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.data.save(self.audio)
        self.assertEqual(len(self.data.samples()), 1)
        self.assertEqual(self.data.undo_name(), original)


class ResamplingTailTests(unittest.TestCase):
    def test_stop_preserves_tail_at_native_sample_rates(self):
        for rate in (16000, 44100, 48000):
            with self.subTest(rate=rate):
                audio = AudioFrames(rate)
                samples = np.ones(rate, dtype=np.float32) * 0.1
                result = []
                for start in range(0, len(samples), 357):
                    result.extend(audio.push(samples[start:start + 357]))
                result.append(audio.finish())
                self.assertEqual(len(np.concatenate(result)), 16000)


class PlaybackTests(unittest.TestCase):
    class OutputProcess:
        def __init__(self, code=0, message=b""):
            self.accepted = threading.Event()
            self.drained = threading.Event()
            self.returncode = None
            self.code = code
            self.message = message
            self.audio = None

        def communicate(self, audio=None, timeout=None):
            self.audio = audio
            self.accepted.set()
            if not self.drained.wait(timeout=2):
                raise AssertionError("O teste não liberou a reprodução")
            self.returncode = self.code
            return None, self.message

        def poll(self):
            return self.returncode

        def terminate(self):
            self.code = -15
            self.drained.set()

        kill = terminate

    def start(self, process):
        samples = np.linspace(-0.1, 0.1, 16000, dtype=np.float32)
        with patch("xupon.voice_interaction.speech_output.playback.Path.is_socket", return_value=True), \
                patch("xupon.voice_interaction.speech_output.playback.Path.is_file", return_value=True), \
                patch("xupon.voice_interaction.speech_output.playback.subprocess.Popen", return_value=process):
            player = Playback(samples)
        self.assertTrue(process.accepted.wait(timeout=1))
        self.assertEqual(process.audio, samples.astype("<f4").tobytes())
        return player

    def test_completion_waits_until_sound_has_drained(self):
        process = self.OutputProcess()
        player = self.start(process)
        try:
            # Todos os bytes já foram enviados, mas ainda há áudio no dispositivo.
            self.assertTrue(player.active)
            process.drained.set()
            self.assertTrue(player.done.wait(timeout=1))
            self.assertFalse(player.active)
            self.assertIsNone(player.completion_error())
        finally:
            player.stop()

    def test_stop_interrupts_playback_and_reaps_writer(self):
        player = self.start(self.OutputProcess())
        player.stop()
        self.assertFalse(player.active)
        self.assertFalse(player.thread.is_alive())
        self.assertIsNone(player.completion_error())

    def test_output_failure_is_reported_instead_of_success(self):
        process = self.OutputProcess(code=1, message=b"Connection refused")
        player = self.start(process)
        try:
            process.drained.set()
            self.assertTrue(player.done.wait(timeout=1))
            self.assertIn("Connection refused", player.completion_error())
        finally:
            player.stop()


class WindowsPlaybackTests(unittest.TestCase):
    def start(self, source, device=None):
        real_popen = subprocess.Popen
        windows_path = "\\\\wsl.localhost\\Ubuntu\\pasta com espaços\\voz ' $() 中文.wav"

        def spawn(command, **kwargs):
            script = base64.b64decode(command[-1]).decode("utf-16-le")
            encoded = re.search(r"FromBase64String\('([^']+)'\)", script)[1]
            config = json.loads(base64.b64decode(encoded).decode())
            self.assertEqual(config["path"], windows_path)
            self.assertEqual(config["device"], device)
            self.assertNotIn(windows_path, script)
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            prefix = "import sys,json,time; from pathlib import Path; cfg=json.loads(sys.argv[1]); emit=lambda event,message: print(json.dumps(dict(event=event,message=message)),flush=True)\n"
            return real_popen([sys.executable, "-c", prefix + source, json.dumps(config)], **kwargs)

        def translated(command, **kwargs):
            value = windows_path if command[-1].endswith("sample.wav") else command[-1]
            return subprocess.CompletedProcess([], 0, value + "\n")

        with patch("xupon.voice_interaction.speech_output.playback.windows_output_device", return_value=device), \
                patch("xupon.voice_interaction.speech_output.playback.shutil.which", return_value="powershell.exe"), \
                patch("xupon.voice_interaction.speech_output.playback.Path.is_file", return_value=True), \
                patch("xupon.voice_interaction.speech_output.playback.subprocess.run", side_effect=translated), \
                patch("xupon.voice_interaction.speech_output.playback.subprocess.Popen", side_effect=spawn):
            return WindowsPlayback(Path("sample.wav"), 1.0)

    def test_selected_output_reaches_native_player_and_is_confirmed(self):
        player = self.start("assert cfg['device']=='headset-endpoint'\nemit('started','Logitech PRO X')\ntime.sleep(.05)\nemit('finished','done')", device="headset-endpoint")
        try:
            self.assertEqual(player.label, "Windows · Logitech PRO X")
            self.assertTrue(player.done.wait(timeout=2))
            self.assertIsNone(player.completion_error())
        finally:
            player.stop()

    def test_output_configuration_is_explicit_and_invalid_settings_do_not_select_another_device(self):
        import json

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audio.json"
            self.assertIsNone(windows_output_device(path))
            for value in (None, "headset-endpoint"):
                path.write_text(json.dumps({"windows_output_device": value}))
                self.assertEqual(windows_output_device(path), value)
            for content in ('{"windows_output_device": 42}', '{"windows_output_device": ""}', '[]', '{broken'):
                path.write_text(content)
                with self.assertRaises(PlaybackError):
                    windows_output_device(path)

    def test_closed_standard_input_does_not_cancel_playback(self):
        player = self.start("assert sys.stdin.read()==''\nemit('started','Test Speaker')\ntime.sleep(.15)\nemit('finished','done')")
        try:
            self.assertTrue(player.ready.is_set())
            self.assertTrue(player.done.wait(timeout=2))
            self.assertIsNone(player.completion_error())
            self.assertFalse(player.active)
        finally:
            player.stop()

    def test_stop_is_sent_to_native_player_and_process_exits(self):
        player = self.start("emit('started','Test Speaker')\nwhile not Path(cfg['cancel']).exists(): time.sleep(.01)\nemit('cancelled','stopped')")
        self.assertTrue(player.active)
        player.stop()
        self.assertFalse(player.active)
        self.assertFalse(player.thread.is_alive())
        self.assertEqual(player.process.returncode, 0)
        self.assertFalse(Path(player.directory.name).exists())
        player.stop()

    def test_missing_start_confirmation_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "sem confirmar|sem iniciar"):
            self.start("pass")

    def test_native_failure_is_reported_before_indicating_playback(self):
        with self.assertRaisesRegex(RuntimeError, "audio unavailable"):
            self.start("emit('error','audio unavailable')\nsys.exit(1)")

    def test_wsl_defaults_to_windows_and_explicit_pulse_is_respected(self):
        with patch("xupon.voice_interaction.speech_output.playback.Path.is_file", return_value=True), \
                patch("xupon.voice_interaction.speech_output.playback.Path.read_text", return_value="6.6-microsoft-standard-WSL2"):
            self.assertEqual(resolve_playback_backend("auto"), "windows")
            self.assertEqual(resolve_playback_backend("pulse"), "pulse")
        with patch("xupon.voice_interaction.speech_output.playback.Path.is_file", return_value=False):
            self.assertEqual(resolve_playback_backend("auto"), "system")

    def test_windows_receives_original_wave_without_loading_linux_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            dataset = Dataset(folder)
            try:
                name = dataset.save(np.zeros(16000, dtype=np.int16))
                path = dataset.directory / name
                original = path.read_bytes()
                with patch.dict(sys.modules, {"sounddevice": None}), patch("xupon.training.collector.WindowsPlayback") as native:
                    result = play(dataset, name, "windows")
                    native.assert_called_once_with(path, 1.0)
                    self.assertIs(result, native.return_value)
                self.assertEqual(path.read_bytes(), original)
            finally:
                dataset.close()

    def test_auto_falls_back_with_visible_warning_when_windows_fails(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            dataset = Dataset(folder)
            try:
                name = dataset.save(np.zeros(16000, dtype=np.int16))
                sd = Mock()
                sd.query_devices.return_value = {"default_samplerate": 16000}
                with patch("xupon.training.collector.resolve_playback_backend", return_value="windows"), \
                        patch("xupon.training.collector.WindowsPlayback", side_effect=RuntimeError("native failed")), \
                        patch.dict(sys.modules, {"sounddevice": sd}), patch("xupon.training.collector.Playback") as pulse:
                    player = play(dataset, name, "auto")
                    self.assertIs(player, pulse.return_value)
                    self.assertIn("Windows indisponível", player.warning)
                    self.assertTrue(pulse.call_args.kwargs["force_pulse"])
                    with self.assertRaisesRegex(RuntimeError, "native failed"):
                        play(dataset, name, "windows")
            finally:
                dataset.close()


if __name__ == "__main__":
    unittest.main()
import base64
import json
import re
import subprocess
import sys
