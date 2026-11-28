"""Behavior tests for transcription."""

import unittest
from xupon.voice_interaction.speech_input.transcription import CommandCapture, SileroVad
from tests.support.recognition import SILENCE, VOICE, capture


class CaptureTests(unittest.TestCase):
    def test_silence_and_short_click_do_not_restart_the_timer(self) -> None:
        """Given a bounded command capture,
        When silence contains an isolated click,
        Then the onset timer does not restart.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L27-L38
        """
        command = capture()
        command.feed(VOICE * 6 + SILENCE * 10)
        command.feed(VOICE)  # A 32 ms click falls short of a new word.
        command.feed(SILENCE * 21)
        self.assertTrue(command.done)
        self.assertEqual(command.reason, "silence")
        self.assertEqual(command.silence_ms, 1024)
        self.assertEqual(command.last_voice_ms, 192)
        before = bytes(command.audio)
        self.assertEqual(command.feed(VOICE), b"")
        self.assertEqual(bytes(command.audio), before)

    def test_new_word_at_the_boundary_has_time_to_be_confirmed(self) -> None:
        """Given a bounded command capture,
        When a word begins at the silence boundary,
        Then it can finish onset confirmation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L40-L51
        """
        command = capture()
        command.feed(VOICE * 6 + SILENCE * 31)
        self.assertEqual(command.silence_ms, 992)
        command.feed(VOICE)
        self.assertFalse(command.done)
        command.feed(VOICE * 2)
        self.assertEqual(command.silence_ms, 0)
        command.feed(SILENCE * 31)
        self.assertFalse(command.done)
        command.feed(SILENCE)
        self.assertTrue(command.done)

    def test_initial_silence_and_continuous_speech_have_limits(self) -> None:
        """Given a bounded command capture,
        When input stays silent or speech is continuous,
        Then both capture durations are bounded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L53-L73
        """
        command = capture()
        command.feed(SILENCE * 15)
        self.assertFalse(command.done)
        command.feed(SILENCE)
        self.assertFalse(
            command.done
        )  # The user has time to start speaking after the green indicator.
        command.feed(SILENCE * 31)
        self.assertFalse(
            command.done
        )  # Passing the old 1.5-second window keeps capture open.
        command.feed(SILENCE * 109)
        self.assertFalse(command.done)
        self.assertEqual(command.elapsed_ms, 4992)
        command.feed(SILENCE)
        self.assertTrue(command.done)
        self.assertFalse(command.has_voice)
        self.assertEqual(command.elapsed_ms, 5024)
        command = capture()
        command.feed(VOICE * 1000)
        self.assertTrue(command.done)
        self.assertEqual(command.elapsed_ms, 30000)
        self.assertEqual(len(command.audio), 16000 * 2 * 30)
        self.assertEqual(command.reason, "limit")

    def test_silero_handles_silence_fan_noise_and_reset_without_modifying_pcm(
        self,
    ) -> None:
        """Given a bounded command capture,
        When Silero receives silence and fan noise across a reset,
        Then classification leaves the PCM unchanged.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L75-L92
        """
        import numpy as np

        vad = SileroVad()
        rng = np.random.default_rng(7)
        t = np.arange(96000) / 16000
        fan = 0.03 * np.sin(2 * np.pi * 120 * t) + rng.normal(0, 0.008, len(t))
        for samples in (np.zeros(96000), fan, np.zeros(96000)):
            command = CommandCapture(vad)
            pcm = (samples * 32767).astype("<i2").tobytes()
            for offset in range(0, len(pcm), 2560):
                command.feed(pcm[offset : offset + 2560])
                if command.done:
                    break
            self.assertTrue(command.done)
            self.assertFalse(command.has_voice)
            self.assertEqual(bytes(command.audio), pcm[: len(command.audio)])
            self.assertGreaterEqual(command.elapsed_ms, 5000)
            self.assertLess(command.elapsed_ms, 5100)
