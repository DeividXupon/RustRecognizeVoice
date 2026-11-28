"""Exercise live capture resets against the public ONNX classifier and real feature extractor."""

from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from openwakeword.model import Model

from xupon.adapters.wake_word.openwakeword.scorer import load_model, reset_model
from xupon.voice_interaction.capture.frames import FRAME_SIZE


CHECKOUT = Path(__file__).resolve().parents[4]


class DetectorResetTests(TestCase):
    def test_reset_restores_warmed_scores_without_running_inference(self) -> None:
        """Given a warmed detector and the public reference wake recording,
        When capture resets after processing speech on successive turns,
        Then resets run no inference and the recording produces the original scores each time.

        Source: docs/engineering/benchmarks.md#first-physical-turn
        """
        model, issue = load_model(CHECKOUT / "models/hey_jarvis_v0.1.onnx")
        self.assertIsNotNone(model, issue)
        audio = np.fromfile(CHECKOUT / "benchmarks/fixtures/wake.s16le", dtype="<i2")
        frames = audio[: len(audio) // FRAME_SIZE * FRAME_SIZE].reshape(-1, FRAME_SIZE)
        expected = [dict(model.predict(frame)) for frame in frames]
        self.assertGreater(max(max(row.values()) for row in expected), 0.5)
        for _ in range(2):
            with (
                patch.object(
                    Model, "reset", side_effect=AssertionError("recomputed embeddings")
                ),
                patch.object(
                    Model,
                    "predict",
                    side_effect=AssertionError("inference during capture reset"),
                ),
            ):
                reset_model(model)
            self.assertEqual([dict(model.predict(frame)) for frame in frames], expected)
