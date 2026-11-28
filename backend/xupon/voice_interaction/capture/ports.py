"""Model inputs for speech onset and end-of-turn inference."""

from typing import Protocol


class ProbabilityModel(Protocol):
    """Score little-endian mono PCM16 at 16 kHz."""

    def probability(self, pcm: bytes, /) -> float:
        """Return a finite probability in the closed interval from zero to one."""
        ...


class VoiceActivityDetector(ProbabilityModel, Protocol):
    """A stateful detector whose context belongs to one continuous capture."""

    def reset(self) -> None:
        """Discard recurrent state after a turn or input discontinuity."""
        ...
