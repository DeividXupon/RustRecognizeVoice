"""Behavior tests for collector."""

import threading
import unittest
from unittest.mock import patch
import numpy as np
from xupon.training.collector import Playback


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
        with (
            patch(
                "xupon.voice_interaction.speech_output.playback.Path.is_socket",
                return_value=True,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.Path.is_file",
                return_value=True,
            ),
            patch(
                "xupon.voice_interaction.speech_output.playback.subprocess.Popen",
                return_value=process,
            ),
        ):
            player = Playback(samples)
        self.assertTrue(process.accepted.wait(timeout=1))
        self.assertEqual(process.audio, samples.astype("<f4").tobytes())
        return player

    def test_completion_waits_until_sound_has_drained(self) -> None:
        """Given a sample player with a synthetic speaker,
        When all data is written but sound is still draining,
        Then completion is withheld until drain.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L176-L187
        """
        process = self.OutputProcess()
        player = self.start(process)
        try:
            # All bytes have been sent while the device still has audio to play.
            self.assertTrue(player.active)
            process.drained.set()
            self.assertTrue(player.done.wait(timeout=1))
            self.assertFalse(player.active)
            self.assertIsNone(player.completion_error())
        finally:
            player.stop()

    def test_stop_interrupts_playback_and_reaps_writer(self) -> None:
        """Given a sample player with a synthetic speaker,
        When playback is stopped,
        Then the output is interrupted and its writer reaped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L189-L194
        """
        player = self.start(self.OutputProcess())
        player.stop()
        self.assertFalse(player.active)
        self.assertFalse(player.thread.is_alive())
        self.assertIsNone(player.completion_error())

    def test_output_failure_is_reported_instead_of_success(self) -> None:
        """Given a sample player with a synthetic speaker,
        When the output process fails,
        Then playback reports failure.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L196-L204
        """
        process = self.OutputProcess(code=1, message=b"Connection refused")
        player = self.start(process)
        try:
            process.drained.set()
            self.assertTrue(player.done.wait(timeout=1))
            self.assertIn("Connection refused", player.completion_error())
        finally:
            player.stop()
