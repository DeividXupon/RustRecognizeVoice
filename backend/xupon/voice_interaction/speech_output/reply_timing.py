"""Convert the reply audio playhead and synthesized duration for the terminal."""

from typing import TypedDict


class ReplyTiming(TypedDict):
    """Audible position in milliseconds and total duration once synthesis knows it."""

    played_ms: int
    duration_ms: int | None


def reply_timing(played_seconds: float, duration_seconds: float | None) -> ReplyTiming:
    """Use audio time rather than elapsed turn time to pace the visible reply."""
    duration = max(1, round(duration_seconds * 1000)) if duration_seconds else None
    played = max(0, round(played_seconds * 1000))
    return {
        "played_ms": min(played, duration) if duration is not None else played,
        "duration_ms": duration,
    }
