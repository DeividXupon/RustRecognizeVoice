"""Provider-independent calls and feature contracts used by the conversation executor."""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict

from xupon.features.calendar.records import CalendarResult
from xupon.features.people.records import Profile


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A selected function with its JSON arguments and optional provider correlation ID."""
    name: str
    arguments: dict[str, object]
    identifier: str | None = None


@dataclass(frozen=True, slots=True)
class ToolDecision:
    """Collect the function calls, text and completion flag from one model decision."""
    calls: tuple[ToolCall, ...]
    text: tuple[str, ...]
    complete: bool


class ToolSession(Protocol):
    """Keep tool selection and the resulting model reply in the same provider conversation."""
    @property
    def complete(self) -> bool:
        """Indicate whether the model finished its current decision."""
        ...

    async def decide(self, instructions: Sequence[str], declarations: Sequence[dict[str, object]],
                     token_limit: int | None) -> ToolDecision:
        """Offer only the supplied declarations and return the resulting structured decision."""
        ...

    def finish(self, call: ToolCall, result: dict[str, object], instruction: str,
               reply_schema: dict[str, object]) -> AsyncGenerator[ToolCall | str, None]:
        """Attach the tool's result and stream final text or another proposed call."""
        ...


class ManagedTool(Protocol):
    """Support cleanup from the batch worker and the async pipeline."""
    def close(self) -> None:
        """Release synchronously owned resources."""
        ...
    async def aclose(self) -> None:
        """Release resources from the async lifecycle."""
        ...


class Research(ManagedTool, Protocol):
    """A web-research capability that returns evidence for a grounded answer."""
    async def search(self, query: str, *, conversation_id: str | None = None) -> dict[str, object]:
        """Run a query with optional session continuity and return text and source records."""
        ...


class Forecast(Protocol):
    """Supply a forecast for validated place and date arguments."""
    async def forecast(self, arguments: dict[str, object], /) -> dict[str, object]:
        """Return normalized conditions and their source using the configured regional units."""
        ...


class Calendar(Protocol):
    """Provide a local event inventory and execute validated calendar commands."""
    def routing_context(self) -> str:
        """Return a bounded summary for resolving calendar references."""
        ...
    async def execute(self, arguments: dict[str, object], /, *,
                      author: dict[str, str] | None = None) -> CalendarResult:
        """Apply the operation under the supplied author and return committed calendar state."""
        ...


class MediaControl(ManagedTool, Protocol):
    """Execute a configured media action against a selected destination."""
    async def execute(self, game: str, *, destination: str,
                      conversation_id: str | None = None) -> dict[str, object]:
        """Return the observed action result for this game and destination."""
        ...


@dataclass(frozen=True, slots=True)
class ToolServices:
    """Features available to this worker instance. An absent service removes its branch from routing."""
    research: Research | None = None
    play_tv: MediaControl | None = None
    weather: Forecast | None = None
    calendar: Calendar | None = None


class Author(TypedDict):
    """The stable person ID and display name required by protected household operations."""
    id: str
    name: str


class ToolActor(Protocol):
    """Perform identity checks and notification onboarding for the current turn."""
    def requested_notification_action(self) -> str | None:
        """Return the action implied by an active notification setup exchange."""
        ...
    def settings_snapshot(self) -> dict[str, object]:
        """Build the settings data to present for the selected profile."""
        ...
    async def notification(self, arguments: dict[str, object], *, routed: bool = False) -> str:
        """Apply a notification command in the current identity context."""
        ...
    def supply_author(self, arguments: dict[str, object]) -> tuple[dict[str, object] | None, Profile | None, str]:
        """Resolve a pending request's owner or return the next clarification."""
        ...
    def identity_prompt(self, reply: str) -> None:
        """Bind clarification text to the pending calendar request."""
        ...
    def guard_calendar(self, args: dict[str, object]) -> tuple[Profile | None, str]:
        """Return the current author or a prompt asking whose calendar should change."""
        ...
    def require_access(self, profile: Author, name: str, args: dict[str, object]) -> None:
        """Require proof of ownership before a protected operation proceeds."""
        ...
    def calendar_committed(self) -> None:
        """Release pending calendar identity state only after commit."""
        ...
    async def after_creation(self, profile: Profile) -> str:
        """Return any notification setup instructions following successful event creation."""
        ...
