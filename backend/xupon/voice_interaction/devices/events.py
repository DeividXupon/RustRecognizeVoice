"""Decode the native host's JSON event fields before updating capture or playback."""

from typing import TypedDict, cast


class HostEvent(TypedDict, total=False):
    """A wire notification. Optional fields depend on the event kind and host version."""

    event: str
    kind: str
    message_code: str
    message: str
    device: str
    input_name: str
    output_name: str
    generation: int
    discard_through_sequence: int
    turn_id: int
    played_frames: int
    waiting: bool
    ready: bool
    aec_ready: bool


def parse_host_event(value: object) -> HostEvent:
    """Check known fields before handing the event to either thread. Keep extension fields intact."""
    if not isinstance(value, dict):
        raise ValueError("expected an audio host event object")
    for keys, expected in (
        (("event", "kind", "message_code", "message", "device", "input_name", "output_name"), str),
        (("generation", "discard_through_sequence", "turn_id", "played_frames"), int),
        (("waiting", "ready", "aec_ready"), bool),
    ):
        if any(key in value and type(value[key]) is not expected for key in keys):
            raise ValueError("invalid audio host event field")
    return cast(HostEvent, value)
