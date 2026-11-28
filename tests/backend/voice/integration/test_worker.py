"""Behavior tests for worker."""

import unittest
from pathlib import Path
import numpy as np
from xupon.voice_interaction.capture.frames import AudioFrames, FRAME_SIZE, VoiceCleaner
from xupon.adapters.wake_word.openwakeword.scorer import (
    load_model,
    predict_frame,
    warm_up_model,
)


class AudioTests(unittest.TestCase):
    def test_four_seconds_of_synthetic_silence_are_discarded_on_load(
        self,
    ) -> None:
        """Given the worker's PCM and detector boundary,
        When the model loads,
        Then four seconds of synthetic warm-up silence are discarded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L11-L29
        """

        class FakeModel:
            def __init__(self):
                self.frames = []

            def predict(self, frame):
                self.frames.append(frame.copy())
                return {"xupon": 1.0}

        model = FakeModel()
        self.assertIsNone(warm_up_model(model))
        self.assertEqual(len(model.frames), 50)
        self.assertEqual(sum(len(f) for f in model.frames), 4 * 16000)
        self.assertTrue(all(f.dtype == np.int16 and not f.any() for f in model.frames))

    def test_stereo_downmix_and_partial_frame(self) -> None:
        """Given the worker's PCM and detector boundary,
        When stereo input ends with a partial frame,
        Then downmix and framing preserve the remaining samples.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L31-L40
        """
        audio = AudioFrames(16000)
        data = np.full((FRAME_SIZE - 10, 2), 0.5, dtype=np.float32)
        self.assertEqual(list(audio.push(data)), [])
        chunks = list(audio.push(np.full((20, 2), 0.5, dtype=np.float32)))
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].dtype, np.int16)
        self.assertEqual(chunks[0].shape, (FRAME_SIZE,))
        np.testing.assert_array_equal(chunks[0], 16384)
        self.assertEqual(audio.pending.size, 10)

    def test_resampling_keeps_duration_and_frequency_across_chunks(self) -> None:
        """Given the worker's PCM and detector boundary,
        When a tone is resampled in separate chunks,
        Then duration and frequency are preserved across boundaries.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L42-L54
        """
        for rate in (44100, 48000):
            with self.subTest(rate=rate):
                audio = AudioFrames(rate)
                samples = (
                    0.5 * np.sin(2 * np.pi * 440 * np.arange(rate * 2) / rate)
                ).astype(np.float32)
                chunks = []
                for start in range(0, len(samples), 701):
                    chunks.extend(audio.push(samples[start : start + 701]))
                result = np.concatenate(chunks)
                self.assertGreater(len(result), 16000 * 1.8)
                self.assertLessEqual(len(result), 16000 * 2)
                frequency = np.argmax(np.abs(np.fft.rfft(result))) * 16000 / len(result)
                self.assertAlmostEqual(frequency, 440, delta=2)

    def test_missing_model_never_falls_back_to_another_word(self) -> None:
        """Given the worker's PCM and detector boundary,
        When the configured wake model is missing,
        Then no other wake word is selected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L56-L62
        """
        model, message = load_model(Path("/nonexistent/xupon.onnx"))
        self.assertIsNone(model)
        self.assertIn("Modelo ausente", message)
        level, score = predict_frame(None, np.zeros(FRAME_SIZE, dtype=np.int16))
        self.assertIsNone(score)
        self.assertEqual(level, -90.0)

    def test_clipping_and_invalid_audio(self) -> None:
        """Given the worker's PCM and detector boundary,
        When audio clips or contains invalid samples,
        Then PCM conversion bounds or rejects the input as specified.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L64-L69
        """
        audio = AudioFrames(16000)
        chunk = next(audio.push(np.full(FRAME_SIZE, 10, dtype=np.float32)))
        self.assertEqual(int(chunk.max()), 32767)
        with self.assertRaises(ValueError):
            list(audio.push(np.full(FRAME_SIZE, np.nan, dtype=np.float32)))


class NoiseReductionTests(unittest.TestCase):
    def filtered(self, pcm, chunk_size):
        cleaner = VoiceCleaner()
        pieces = [
            cleaner.push(pcm[i : i + chunk_size])
            for i in range(0, len(pcm), chunk_size)
        ]
        pieces.append(cleaner.finish())
        cleaner.close()  # Closing after a flush must be safe.
        return np.concatenate(pieces)

    def test_stationary_hiss_is_reduced_without_changing_duration(self) -> None:
        """Given a streaming audio filter,
        When stationary hiss accompanies speech,
        Then hiss is reduced without changing the sample duration.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L80-L87
        """
        noise = np.random.default_rng(713).normal(0, 400, 48000).astype(np.int16)
        output = self.filtered(noise, 357)
        self.assertEqual(len(output), len(noise))
        self.assertEqual(output.dtype, np.int16)

        def rms(data):
            return np.sqrt(np.mean(data.astype(np.float64) ** 2))

        reduction_db = 20 * np.log10(rms(noise[16000:]) / max(rms(output[16000:]), 1))
        self.assertGreater(reduction_db, 10)

    def test_chunk_boundaries_do_not_create_discontinuities(self) -> None:
        """Given a streaming audio filter,
        When the same signal crosses multiple chunk boundaries,
        Then processing introduces no discontinuities.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L89-L91
        """
        data = np.random.default_rng(18).normal(0, 1000, 19643).astype(np.int16)
        np.testing.assert_array_equal(
            self.filtered(data, 357), self.filtered(data, 1280)
        )

    def test_short_tails_and_silence_are_not_dropped_or_amplified(self) -> None:
        """Given a streaming audio filter,
        When the stream ends in silence or a short tail,
        Then the tail survives without amplifying silence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L93-L98
        """
        for length in (1, 159, 160, 161, 1280, 1327):
            with self.subTest(length=length):
                result = self.filtered(np.zeros(length, dtype=np.int16), 357)
                self.assertEqual(len(result), length)
                np.testing.assert_array_equal(result, 0)

    def test_filtered_resampling_preserves_recording_length(self) -> None:
        """Given a streaming audio filter,
        When resampling also applies the filter,
        Then the recording retains its expected length.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker.py#L100-L110
        """
        for rate in (16000, 44100, 48000):
            with self.subTest(rate=rate):
                frames = AudioFrames(rate, clean_audio=True)
                samples = (
                    np.random.default_rng(20).normal(0, 0.01, rate).astype(np.float32)
                )
                output = []
                for start in range(0, len(samples), 357):
                    output.extend(frames.push(samples[start : start + 357]))
                self.assertTrue(all(len(chunk) == FRAME_SIZE for chunk in output))
                output.append(frames.finish())
                self.assertEqual(len(np.concatenate(output)), 16000)
