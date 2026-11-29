"""Types for the Sherpa-ONNX speaker-embedding bindings used by Xupon."""

import numpy as np
from numpy.typing import NDArray

class OnlineStream:
    def accept_waveform(
        self, sample_rate: int, waveform: NDArray[np.float32]
    ) -> None: ...
    def input_finished(self) -> None: ...

class SpeakerEmbeddingExtractorConfig:
    def __init__(
        self,
        model: str,
        num_threads: int = 1,
        debug: bool = False,
        provider: str = "cpu",
    ) -> None: ...

class SpeakerEmbeddingExtractor:
    def __init__(self, config: SpeakerEmbeddingExtractorConfig) -> None: ...
    @property
    def dim(self) -> int: ...
    def create_stream(self) -> OnlineStream: ...
    def is_ready(self, stream: OnlineStream) -> bool: ...
    def compute(self, stream: OnlineStream) -> list[float]: ...
