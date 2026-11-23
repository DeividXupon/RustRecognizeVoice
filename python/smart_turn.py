"""Smart Turn v3.2 local em CPU; decisões assíncronas, sem chamadas externas."""

import hashlib
import math
from pathlib import Path
import queue
import threading
import time

MODEL_PATH = "models/smart-turn-v3.2-cpu.onnx"
MODEL_SHA256 = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"
SAMPLE_RATE = 16_000
CONTEXT_S = 8


class SmartTurn:
    """Extrator Whisper oficial + ONNX quantizado; não requer Torch nem GPU."""

    def __init__(self, path=MODEL_PATH):
        path = Path(path)
        if not path.is_file():
            raise RuntimeError("Smart Turn não instalado; usando pausa de 1 s. Execute scripts/download-models.py.")
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != MODEL_SHA256:
                raise RuntimeError("Modelo Smart Turn inválido; usando pausa de 1 s. Baixe os modelos novamente.")
        try:
            import numpy as np
            import onnxruntime as ort
            from transformers import WhisperFeatureExtractor
        except ImportError as error:
            raise RuntimeError("Falta o extrator Smart Turn; usando pausa de 1 s. Atualize as dependências Python.") from error
        self.np = np
        self.extractor = WhisperFeatureExtractor(chunk_length=CONTEXT_S)
        options = ort.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(path), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def probability(self, pcm):
        if not pcm or len(pcm) % 2:
            raise ValueError("Smart Turn requer PCM mono de 16 bits e 16 kHz.")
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
            raise ValueError("O detector local retornou uma probabilidade inválida.")
        return probability


class TurnDetectorWorker:
    """Uma inferência ativa e uma pendente; reset invalida inclusive a ativa."""

    def __init__(self, detector):
        self.detector = detector
        self.jobs = queue.Queue(maxsize=1)
        self.results = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.generation = 0
        self.thread = threading.Thread(target=self._run, name="smart-turn", daemon=True)
        self.thread.start()

    @staticmethod
    def _clear(items):
        try:
            items.get_nowait()
        except queue.Empty:
            pass

    def reset(self):
        with self.lock:
            self.generation += 1
            self._clear(self.jobs)
            self._clear(self.results)

    def submit(self, token, pcm):
        with self.lock:
            if self.stopped.is_set():
                return False
            self._clear(self.jobs)
            # A análise só precisa da cauda. Nunca guarda o histórico de outras falas.
            self.jobs.put_nowait((self.generation, token, bytes(pcm[-SAMPLE_RATE * CONTEXT_S * 2:])))
            return True

    def poll(self):
        try:
            return self.results.get_nowait()
        except queue.Empty:
            return None

    def _run(self):
        while not self.stopped.is_set():
            try:
                generation, token, pcm = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            started = time.monotonic()
            result = dict(token=token, probability=None, error=None)
            try:
                probability = self.detector.probability(pcm)
                if not math.isfinite(probability) or not 0 <= probability <= 1:
                    raise ValueError()
                result["probability"] = probability
            except Exception:
                result["error"] = "Smart Turn indisponível; usando pausa de 1 s."
            result["duration_ms"] = (time.monotonic() - started) * 1000
            with self.lock:
                if generation == self.generation and not self.stopped.is_set():
                    self._clear(self.results)
                    self.results.put_nowait(result)

    def close(self, wait=True):
        self.stopped.set()
        self.reset()
        self.thread.join(timeout=0.2 if wait else 0)
