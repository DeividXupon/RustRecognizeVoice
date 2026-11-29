"""Capture and playback report named events with event-specific fields."""

from typing import Protocol, TypedDict, cast


class EventPublisher(Protocol):
    """Deliver a worker event to its terminal or in-process consumer."""

    def __call__(self, event: str, **fields: object) -> None:
        """Publish all fields together so a consumer sees one complete state update."""
        ...


class TurnFields(TypedDict, total=False):
    """Fields consumed by turn coordination. Other progress metadata travels through unchanged."""

    id: int
    revision: int
    phase: str
    text: str
    reason: str
    speaker_id: str
    session_id: str
    profile_id: str
    session: str
    prompt: str
    call: dict[str, object]
    outcome: str
    farewell_kind: str | None
    endpoint_reason: str
    tool: str
    sources: object
    diagnostic_tool_id: str


def turn_fields(fields: dict[str, object]) -> TurnFields:
    """Check fields read by the turn state machine while retaining extension fields for the terminal."""
    for key in (
        "phase",
        "text",
        "reason",
        "speaker_id",
        "session_id",
        "profile_id",
        "session",
        "prompt",
        "outcome",
        "endpoint_reason",
        "tool",
        "diagnostic_tool_id",
    ):
        if key in fields and not isinstance(fields[key], str):
            raise ValueError(f"Invalid turn field {key}")
    farewell = fields.get("farewell_kind")
    if farewell is not None and not isinstance(farewell, str):
        raise ValueError("Invalid farewell kind")
    for key in ("id", "revision"):
        if key in fields and type(fields[key]) is not int:
            raise ValueError(f"Invalid turn field {key}")
    if "call" in fields and not isinstance(fields["call"], dict):
        raise ValueError("Invalid pending tool call")
    return cast(TurnFields, fields)
