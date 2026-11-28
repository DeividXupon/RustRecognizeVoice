"""Behavior tests for collector."""

import unittest
import numpy as np
from xupon.voice_interaction.capture.frames import AudioFrames


class ResamplingTailTests(unittest.TestCase):
    def test_stop_preserves_tail_at_native_sample_rates(self) -> None:
        """Given capture at a native device rate,
        When recording stops with buffered samples,
        Then resampling includes the final audio tail.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_collector.py#L127-L136
        """
        for rate in (16000, 44100, 48000):
            with self.subTest(rate=rate):
                audio = AudioFrames(rate)
                samples = np.ones(rate, dtype=np.float32) * 0.1
                result = []
                for start in range(0, len(samples), 357):
                    result.extend(audio.push(samples[start : start + 357]))
                result.append(audio.finish())
                self.assertEqual(len(np.concatenate(result)), 16000)
