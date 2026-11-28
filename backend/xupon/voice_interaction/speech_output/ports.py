"""Speech synthesis returns mono PCM16 at 24 kHz for streaming and WAV for batch playback."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterable
from threading import Event
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from xupon.voice_interaction.speech_output.reactions import ExpressionTrack


class VoiceError(Exception):
    """A synthesis failure that can be displayed without revealing credentials."""


class Cancelled(Exception):
    """The current batch request was cancelled by its owner."""


class SpeechSynthesizer(Protocol):
    """Consume incremental text and produce ordered mono 24 kHz PCM16."""
    def stream(self, text_iterator: AsyncIterable[str]) -> AsyncGenerator[bytes, None]:
        """Yield PCM in playback order until the text source finishes or the consumer cancels."""
        ...
    async def aclose(self) -> None:
        """Release owned asynchronous synthesis resources."""
        ...


class BatchSpeechSynthesizer(Protocol):
    """Render a full reply into a playable WAV with cancellation."""
    def synthesize(self, text: str, cancelled: Event) -> bytes:
        """Return validated WAV bytes or signal cancellation or a display-safe voice failure."""
        ...


@runtime_checkable
class AlignedSpeechSynthesizer(Protocol):
    """Optional capability for synchronizing visual expressions with synthesized audio."""
    supports_expression_alignment: bool

    def stream(self, text_iterator: AsyncIterable[str], *,
               expressions: ExpressionTrack) -> AsyncGenerator[bytes, None]:
        """Stream PCM and update expression timing using provider alignment."""
        ...


@runtime_checkable
class FixedPromptSynthesizer(Protocol):
    """Optional capability for rendering or replaying a known local prompt."""
    def fixed_prompt(self, text: str) -> AsyncGenerator[bytes, None]:
        """Yield PCM for the selected fixed prompt and current voice."""
        ...
