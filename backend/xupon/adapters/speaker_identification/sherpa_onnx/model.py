"""Download and verify the public CAM++ INT8 model and run its Sherpa-ONNX encoder."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

import numpy as np
from huggingface_hub import hf_hub_download
from numpy.typing import NDArray

from xupon.bootstrap.regional import message as localized
from xupon.features.people.identification import SpeakerError

REPOSITORY = "Luigi/campplus-zh-en-onnx"
REVISION = "aa79cf9b8628a46ca362bf9bf7cde226a470a282"
MODEL_FILE = "campplus_zh_en_int8.onnx"
MODEL_DIR = Path("models") / "sherpa-onnx-campplus-int8"
MODEL_SIZE = 8_595_767
MODEL_SHA256 = "27bbb97acd182a8d16aff8e8743d2a54b66450773b84cae140483fe8049bd67d"
SAMPLE_RATE = 16_000
MAX_SAMPLES = 5 * SAMPLE_RATE
Vector = NDArray[np.float32]


def _verified(path: Path) -> bool:
    """Check the pinned size and digest before sending a file to the native runtime."""
    try:
        if path.stat().st_size != MODEL_SIZE:
            return False
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest() == MODEL_SHA256
    except OSError:
        return False


def prepare_model(directory: Path) -> Path:
    """Load a verified cache offline or fetch just the pinned weight file anonymously."""
    path = directory / MODEL_FILE
    if _verified(path):
        return path
    try:
        hf_hub_download(
            REPOSITORY,
            MODEL_FILE,
            revision=REVISION,
            local_dir=directory,
            token=False,
            force_download=path.exists(),
            etag_timeout=8,
        )
    except Exception as error:
        raise SpeakerError(localized("identifier.sherpa_download_failed")) from error
    if not _verified(path):
        raise SpeakerError(localized("identifier.sherpa_invalid_model"))
    return path


def speech_samples(pcm: bytes) -> Vector | None:
    """Use up to five seconds of PCM16. Skip clips under a second or near silence."""
    if len(pcm) < 2 * SAMPLE_RATE or len(pcm) % 2:
        return None
    waveform = np.frombuffer(pcm[: 2 * MAX_SAMPLES], dtype="<i2").astype(np.float32)
    waveform /= 32768
    # Reject DC and near-silence below about -50 dBFS that still produce vectors.
    return waveform if np.std(waveform) >= 0.003 else None


def unit_vector(vector: Vector) -> Vector | None:
    """Normalize a usable embedding for cosine comparison."""
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 and math.isfinite(norm) else None


class CampPlus:
    """Hold one CPU-only embedding extractor inside the speaker worker."""

    def __init__(self, directory: Path) -> None:
        """Verify the cached model and load the native runtime on first use."""
        try:
            from sherpa_onnx import (
                SpeakerEmbeddingExtractor,
                SpeakerEmbeddingExtractorConfig,
            )
        except (ImportError, OSError) as error:
            raise SpeakerError(
                localized("identifier.sherpa_dependency_failed")
            ) from error

        model = prepare_model(directory)
        try:
            config = SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=1)
            self._extractor = SpeakerEmbeddingExtractor(config)
        except (RuntimeError, ValueError, OSError) as error:
            raise SpeakerError(localized("identifier.sherpa_load_failed")) from error

    def embed(self, waveform: Vector) -> Vector | None:
        """Extract one normalized speaker vector from bounded 16 kHz speech."""
        stream = self._extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, waveform)
        stream.input_finished()
        if not self._extractor.is_ready(stream):
            return None
        embedding = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        if embedding.shape != (self._extractor.dim,):
            return None
        return unit_vector(embedding)
