"""Load and score an openWakeWord binary classifier."""

from __future__ import annotations

import contextlib
import sys
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.frames import FRAME_SIZE
from xupon.voice_interaction.devices.ports import PCM16Samples


class WakeModel(Protocol):
    """The temporal classifier operations used during capture and device resets."""

    def predict(self, frame: PCM16Samples, /) -> Mapping[str, float]:
        """Return a named probability for the next PCM16 frame."""
        ...

    def reset(self) -> None:
        """Forget audio features accumulated before a capture discontinuity."""
        ...


def warm_up_model(model: WakeModel) -> None:
    """Feed four seconds of synthetic silence to prime model state before publishing scores."""
    import numpy as np
    with contextlib.redirect_stdout(sys.stderr):
        for _ in range(50):
            model.predict(np.zeros(FRAME_SIZE, dtype=np.int16))


def reset_model(model: WakeModel) -> None:
    """Reset temporal features and restore the same warm-up used at startup."""
    model.reset()
    warm_up_model(model)


def load_model(path: Path) -> tuple[WakeModel | None, str | None]:
    """Validate the binary classifier and its companion models. Return a displayable error on failure."""
    if not path.is_file():
        return None, localized("scorer.model_missing_import_a_trained_openwakeword", path=path)
    if path.suffix.lower() != ".onnx":
        return None, localized("scorer.select_an_openwakeword_model_in_onnx")
    shared = path.parent
    missing = [name for name in ("melspectrogram.onnx", "embedding_model.onnx") if not (shared / name).is_file()]
    if missing:
        return None, localized("scorer.audio_models_missing_in_run_scripts", shared=shared, value2=', '.join(missing), value3=shared)
    try:
        with contextlib.redirect_stdout(sys.stderr):
            from openwakeword.model import Model

            model = Model(
                wakeword_models=[str(path.resolve())],
                inference_framework="onnx",
                melspec_model_path=str((shared / "melspectrogram.onnx").resolve()),
                embedding_model_path=str((shared / "embedding_model.onnx").resolve()),
                ncpu=1,
                device="cpu",
            )
        # This single-word interface requires a binary classifier.
        if len(model.models) != 1 or next(iter(model.model_outputs.values())) != 1:
            return None, localized("scorer.expected_a_binary_openwakeword_classifier_for")
        warm_up_model(model)
        return model, None
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        return None, localized("scorer.could_not_load_the_model_check", error=error)


def predict_frame(model: WakeModel | None, frame: PCM16Samples) -> tuple[float, float | None]:
    """Compute dBFS and an optional finite probability for one capture frame. Reject invalid model output."""
    import numpy as np

    normalized = frame.astype(np.float32) / 32768.0
    level_db = max(-90.0, 20.0 * float(np.log10(max(float(np.sqrt(np.mean(normalized ** 2))), 1e-9))))
    score = None
    if model is not None:
        with contextlib.redirect_stdout(sys.stderr):
            predictions = model.predict(frame)
        if len(predictions) != 1:
            raise ValueError(localized("scorer.expected_one_wake_word_classification_score"))
        score = float(next(iter(predictions.values())))
        if not np.isfinite(score) or not 0.0 <= score <= 1.0:
            raise ValueError(localized("scorer.the_model_returned_an_invalid_score"))
    return level_db, score
