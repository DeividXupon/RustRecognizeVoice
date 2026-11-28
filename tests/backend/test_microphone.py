import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

from xupon.adapters.audio.portaudio.microphone import InputError, Microphone, PulseInput, open_input


class RecoveryTests(unittest.TestCase):
    def source(self, samples=None):
        source = Mock()
        source.name, source.sample_rate = "Test microphone", 44100
        source.read.return_value = samples
        return source

    def microphone(self, factory):
        now, states = [0.0], []
        mic = Microphone(None, lambda *state: states.append(state), factory, clock=lambda: now[0])
        self.addCleanup(mic.close)
        return mic, now, states

    def test_stalled_input_is_closed_and_replaced_without_inventing_audio(self):
        before = self.source(np.ones(882, dtype=np.float32))
        after = self.source(np.full(882, .25, dtype=np.float32))
        factory = Mock(side_effect=[before, after])
        mic, now, states = self.microphone(factory)
        np.testing.assert_array_equal(mic.read(), before.read.return_value)
        self.assertEqual(mic.generation, 1)
        before.read.return_value = None
        now[0] = 1.5
        self.assertIsNone(mic.read())
        self.assertTrue(mic.waiting)
        before.close.assert_called_once()
        self.assertTrue(states[-1][0])
        now[0] = 2.0
        np.testing.assert_array_equal(mic.read(), after.read.return_value)
        self.assertEqual(mic.generation, 2)
        self.assertFalse(mic.waiting)
        self.assertEqual([state[0] for state in states], [False, True, False])
        self.assertEqual(mic.sample_rate, 44100)

    def test_eof_recovers_and_shutdown_reaps_only_the_current_source(self):
        before, after = self.source(), self.source(np.zeros(882, dtype=np.float32))
        before.read.side_effect = InputError("disconnected")
        mic, now, states = self.microphone(Mock(side_effect=[before, after]))
        self.assertIsNone(mic.read())
        now[0] = .5
        self.assertIsNotNone(mic.read())
        mic.close()
        mic.close()
        before.close.assert_called_once()
        after.close.assert_called_once()

    def test_retries_are_bounded_when_driver_never_opens(self):
        factory = Mock(side_effect=OSError("device missing"))
        mic, now, states = self.microphone(factory)
        for moment in (0, .5):
            now[0] = moment
            self.assertIsNone(mic.read())
        now[0] = 1
        with self.assertRaisesRegex(InputError, "3 tentativas"):
            mic.read()
        self.assertEqual(factory.call_count, 3)
        self.assertTrue(all(state[0] for state in states))
        self.assertEqual(mic.generation, 0)

    def test_open_without_audio_is_not_reported_connected_and_brief_recovery_does_not_reset_limit(self):
        source = self.source()
        mic, now, states = self.microphone(Mock(return_value=source))
        mic.read()
        self.assertFalse(states)
        now[0] = 1.5
        mic.read()
        now[0] = 2
        source.read.return_value = np.zeros(882, dtype=np.float32)
        mic.read()
        self.assertEqual(mic.failures, 1)
        now[0] = 12
        mic.read()
        self.assertEqual(mic.failures, 0)

    def test_default_wsl_input_avoids_alsa_and_explicit_device_is_respected(self):
        with patch("xupon.adapters.audio.portaudio.microphone.Path.is_socket", return_value=True), \
                patch("xupon.adapters.audio.portaudio.microphone.PulseInput") as pulse, patch("xupon.adapters.audio.portaudio.microphone.SoundDeviceInput") as sd:
            self.assertIs(open_input(None), pulse.return_value)
            sd.assert_not_called()
            self.assertIs(open_input(3), sd.return_value)
            sd.assert_called_once_with(3)


class PulseTests(unittest.TestCase):
    def test_split_samples_are_preserved_and_dead_process_is_reported(self):
        original = subprocess.Popen
        samples = np.array([.125, -.25, .5], dtype="<f4")
        script = ("import os,time; data=" + repr(samples.tobytes()) +
                  "; os.write(1,data[:3]); time.sleep(.05); os.write(1,data[3:])")
        def spawn(command, **kwargs):
            self.assertIn("--record", command)
            self.assertIn("--device=@DEFAULT_SOURCE@", command)
            self.assertNotIn("--playback", command)
            return original([sys.executable, "-c", script], **kwargs)
        with patch("xupon.adapters.audio.portaudio.microphone.subprocess.Popen", side_effect=spawn):
            mic = PulseInput()
        chunks = []
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    chunk = mic.read(.1)
                except InputError:
                    break
                if chunk is not None:
                    chunks.append(chunk)
            else:
                self.fail("EOF não foi detectado")
            np.testing.assert_array_equal(np.concatenate(chunks), samples)
        finally:
            mic.close()
        self.assertIsNotNone(mic.process.poll())
        self.assertTrue(mic.process.stdout.closed)


if __name__ == "__main__":
    unittest.main()
