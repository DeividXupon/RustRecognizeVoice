"""Reply generation and structured model calls used by conversation and profile registration."""

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from threading import Event
from typing import Literal, NotRequired, Protocol, TypeAlias, TypedDict

InputSource: TypeAlias = Literal["stt", "text"]
KEYBOARD_SCOPE = "terminal:text"


class AnswerError(Exception):
    """A model failure safe for presentation."""


class Cancelled(Exception):
    """The current batch request was superseded."""


class HistoryItem(TypedDict):
    """One user or model message included in a writer's history."""

    role: Literal["user", "model"]
    text: str
    turn_id: NotRequired[str]


class ReplyContext(TypedDict, total=False):
    """Optional per-request conversation and speaker information for writer adapters."""

    conversation_id: str
    speaker: dict[str, object] | None


class BatchContext(ReplyContext, total=False):
    """The routed batch writer also accepts the stable turn identifier."""

    turn_id: str
    original_message: str
    source: InputSource


class StreamContext(ReplyContext, total=False):
    """Optional controls accepted by streaming writers supporting turn routing."""

    turn_id: str
    clarify: bool
    on_intent: Callable[[str], None]
    original_message: str
    source: InputSource


class ReplyGenerator(Protocol):
    """Stream presentable answer deltas and structured progress events for a single turn."""

    def stream(
        self,
        text: str,
        history: Sequence[HistoryItem] = (),
        *,
        conversation_id: str | None = None,
        clarify: bool = False,
        on_intent: Callable[[str], None] | None = None,
        speaker: dict[str, object] | None = None,
        turn_id: str | None = None,
        original_message: str | None = None,
        source: InputSource = "stt",
    ) -> AsyncGenerator[str | dict[str, object], None]:
        """Yield text or progress events until completion. Closing the generator cancels outstanding work."""
        ...

    async def aclose(self) -> None:
        """Release owned network clients and other asynchronous resources."""
        ...


class BatchReplyGenerator(Protocol):
    """Produce a complete answer on a cancellable background worker."""

    def generate(
        self,
        text: str,
        cancelled: Event,
        history: Sequence[HistoryItem] = (),
        on_research: Callable[[dict[str, object]], None] | None = None,
        conversation_id: str | None = None,
        speaker: dict[str, object] | None = None,
        turn_id: str | None = None,
        original_message: str | None = None,
        source: InputSource = "stt",
    ) -> tuple[str, str]:
        """Return completed answer text and any completion notice, forwarding optional progress callbacks."""
        ...

    def close(self) -> None:
        """Release the resources owned by the batch writer."""
        ...


JSONValue: TypeAlias = (
    None | bool | int | float | str | Sequence["JSONValue"] | Mapping[str, "JSONValue"]
)


class StructuredReply(Protocol):
    """Interpret a feature-specific request against an explicit output schema."""

    def __call__(
        self,
        project: str | None,
        instruction: str,
        data: Mapping[str, JSONValue],
        schema: Mapping[str, JSONValue],
    ) -> dict[str, object]:
        """Return a decoded object for the supplied instruction, input data and schema."""
        ...
