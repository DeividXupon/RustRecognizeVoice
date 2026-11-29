"""Prepare the public Parakeet weights and run the local CPU model."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from huggingface_hub import snapshot_download
from onnx_asr import load_model
from onnxruntime import SessionOptions

from xupon.bootstrap.regional import message as localized

REPOSITORY = "istupakov/parakeet-tdt-0.6b-v3-onnx"
REVISION = "8f23f0c03c8761650bdb5b40aaf3e40d2c15f1ce"
MODEL_DIR = Path("models") / f"parakeet-v3-{REVISION[:12]}"
FILES = {
    "config.json": 97,
    "decoder_joint-model.onnx": 72_520_893,
    "encoder-model.onnx": 41_770_866,
    "encoder-model.onnx.data": 2_435_420_160,
    "nemo128.onnx": 139_764,
    "vocab.txt": 93_939,
}


class SpeechError(RuntimeError):
    """A localized Parakeet failure safe for the terminal and dashboard."""


def model_complete(directory: Path) -> bool:
    """Detect a missing or truncated cache without opening a network connection."""
    try:
        return all(
            (directory / name).stat().st_size == size for name, size in FILES.items()
        )
    except OSError:
        return False


def prepare_model(directory: Path) -> None:
    """Resume the pinned public download as needed and require every model file."""
    if model_complete(directory):
        return
    try:
        snapshot_download(
            REPOSITORY,
            revision=REVISION,
            local_dir=directory,
            allow_patterns=list(FILES),
            max_workers=2,
            token=False,
        )
    except Exception as error:
        raise SpeechError(localized("stt.uncloseai_download_failed")) from error
    if not model_complete(directory):
        raise SpeechError(localized("stt.uncloseai_download_failed"))


class Parakeet:
    """Keep a single local ONNX recognizer ready for subsequent utterances."""

    def __init__(self, directory: Path) -> None:
        """Load the CPU model after completing the optional one-time download."""
        prepare_model(directory)
        options = SessionOptions()
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        try:
            self._asr = load_model(
                "nemo-conformer-tdt",
                directory,
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as error:
            raise SpeechError(localized("stt.uncloseai_load_failed")) from error

    def transcribe(self, pcm: bytearray) -> str:
        """Convert 16 kHz little-endian PCM16 to float samples for Parakeet."""
        if not pcm:
            return ""
        waveform = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        return self._asr.recognize(waveform)
