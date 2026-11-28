"""Evaluate end-of-turn predictions locally without blocking the capture thread."""

from __future__ import annotations

from typing import TYPE_CHECKING, Generic, NotRequired, Protocol, TypedDict, TypeVar

if TYPE_CHECKING:
    from transformers import WhisperFeatureExtractor

import hashlib
import math
import queue
import threading
import time
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.ports import ProbabilityModel

MODEL_PATH = "models/smart-turn-v3.2-cpu.onnx"
MODEL_SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"
SAMPLE_RATE = 16_000
CONTEXT_S = 8


T = TypeVar("T")
Token = TypeVar("Token")
TurnToken = tuple[int, int, int]


class DetectorResult(TypedDict, Generic[Token]):
    """Correlate the probability or failure with the exact audio revision that was scored."""

    token: Token
    probability: float | None
    error: str | None
    duration_ms: NotRequired[float]


class ExtractorFactory(Protocol):
    """Keyword-only subset of the transformers constructor used by the turn detector."""

    def __call__(self, *, chunk_length: int) -> WhisperFeatureExtractor:
        """Create the feature extractor for an audio window measured in seconds."""
        ...


class SmartTurn:
    """Score end-of-turn probability with a verified local ONNX model."""

    def __init__(self, path: str | Path = MODEL_PATH) -> None:
        """Verify the model and create a single-threaded CPU inference session and feature extractor."""
        path = Path(path)
        if not path.is_file():
            raise RuntimeError(localized("smart_turn.smart_turn_is_missing_using_one"))
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != MODEL_SHA256:
                raise RuntimeError(localized("smart_turn.invalid_smart_turn_model_using_one"))
        try:
            import numpy as np
            import onnxruntime as ort
            from transformers import WhisperFeatureExtractor
        except ImportError as error:
            raise RuntimeError(localized("smart_turn.smart_turn_feature_extractor_missing_using")) from error
        self.np = np
        factory: ExtractorFactory = WhisperFeatureExtractor
        self.extractor = factory(chunk_length=CONTEXT_S)
        options = ort.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(path), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def probability(self, pcm: bytes) -> float:
        """Score the most recent context window, left-padding short utterances. Reject odd PCM and invalid scores."""
        if not pcm or len(pcm) % 2:
            raise ValueError(localized("smart_turn.smart_turn_requires_16_bit_16"))
        np = self.np
        size = SAMPLE_RATE * CONTEXT_S
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32)[-size:] / 32768.0
        if audio.size < size:
            audio = np.pad(audio, (size - audio.size, 0))
        features = self.extractor(audio, sampling_rate=SAMPLE_RATE, return_tensors="np",
                                  padding="max_length", max_length=size,
                                  truncation=True, do_normalize=True).input_features
        output = self.session.run(None, {"input_features": np.asarray(features, dtype=np.float32)})
        probability = float(output[0].reshape(-1)[0])
        if not math.isfinite(probability) or not 0 <= probability <= 1:
            raise ValueError(localized("smart_turn.the_local_detector_returned_an_invalid"))
        return probability


class TurnDetectorWorker(Generic[Token]):
    """Run one active inference and retain only the latest pending job for the current generation."""

    def __init__(self, detector: ProbabilityModel) -> None:
        """Start the inference thread with single-slot job and result queues."""
        self.detector = detector
        self.jobs: queue.Queue[tuple[int, Token, bytes]] = queue.Queue(maxsize=1)
        self.results: queue.Queue[DetectorResult[Token]] = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.generation = 0
        self.thread = threading.Thread(target=self._run, name="smart-turn", daemon=True)
        self.thread.start()

    @staticmethod
    def _clear(items: queue.Queue[T]) -> None:
        """Discard the queued item if present without waiting for a producer."""
        try:
            items.get_nowait()
        except queue.Empty:
            pass

    def reset(self) -> None:
        """Invalidate even an in-flight inference before draining both queues."""
        with self.lock:
            self.generation += 1
            self._clear(self.jobs)
            self._clear(self.results)

    def submit(self, token: Token, pcm: bytes | bytearray) -> bool:
        """Replace the pending job with the bounded audio tail. Return False once stopped."""
        with self.lock:
            if self.stopped.is_set():
                return False
            self._clear(self.jobs)
            # Endpoint analysis needs only the tail of the current utterance.
            self.jobs.put_nowait((self.generation, token, bytes(pcm[-SAMPLE_RATE * CONTEXT_S * 2:])))
            return True

    def poll(self) -> DetectorResult[Token] | None:
        """Consume the latest available result without blocking the capture loop."""
        try:
            return self.results.get_nowait()
        except queue.Empty:
            return None

    def _run(self) -> None:
        """Measure inference time and publish failures or probabilities only for the current generation."""
        while not self.stopped.is_set():
            try:
                generation, token, pcm = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            started = time.monotonic()
            result: DetectorResult[Token] = dict(token=token, probability=None, error=None)
            try:
                probability = self.detector.probability(pcm)
                if not math.isfinite(probability) or not 0 <= probability <= 1:
                    raise ValueError()
                result["probability"] = probability
            except Exception:
                result["error"] = localized("transcription.smart_turn_is_unavailable_using_one")
            result["duration_ms"] = (time.monotonic() - started) * 1000
            with self.lock:
                if generation == self.generation and not self.stopped.is_set():
                    self._clear(self.results)
                    self.results.put_nowait(result)

    def close(self, wait: bool = True) -> None:
        """Invalidate outstanding work and optionally wait briefly for the thread to exit."""
        self.stopped.set()
        self.reset()
        self.thread.join(timeout=0.2 if wait else 0)
