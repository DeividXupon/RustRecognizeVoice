"""Ordered PCM capture and recognition notifications at the STT boundary."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, NotRequired, Protocol, TypedDict

if TYPE_CHECKING:
    from xupon.storage.provider_details import ProviderResponse


class RecognitionEvent(TypedDict):
    """Progress, transcript or failure delivered by a recognizer for a single utterance."""

    kind: Literal["retrying", "streaming", "partial", "endpoint", "done", "error"]
    provides_partials: NotRequired[bool]
    text: NotRequired[str]
    word_end_ms: NotRequired[int]
    result_end_ms: NotRequired[int]
    message: NotRequired[str]
    diagnostic: NotRequired[ProviderResponse]


class RecognitionStream(Protocol):
    """Accept ordered mono PCM16 and expose separate finish and cancellation semantics."""

    def send(self, pcm: bytes) -> None:
        """Queue the next captured PCM block, preserving its order."""
        ...

    def finish(self) -> None:
        """Drain accepted audio and request a final transcript."""
        ...

    def cancel(self) -> None:
        """Abandon this utterance and suppress obsolete callbacks."""
        ...


class SpeechRecognizer(Protocol):
    """Create independent streams. Final-only providers declare `provides_partials = False`."""

    provider: str
    model: str
    smart_turn: bool

    def open_stream(
        self, callback: Callable[[RecognitionEvent], None]
    ) -> RecognitionStream:
        """Start one utterance and report its progress through the supplied callback."""
        ...

    def close(self) -> None:
        """Release all recognition resources owned by this instance."""
        ...
