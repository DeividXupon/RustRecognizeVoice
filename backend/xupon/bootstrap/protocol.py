"""Local JSON Lines commands and events shared with the terminal client."""

import json
import sys
import threading
from collections.abc import Callable
from queue import Queue
from typing import Literal, TextIO, TypeAlias, TypedDict, cast


class Control(TypedDict):
    """Terminal commands that carry only a control name."""
    command: Literal["list", "start", "stop", "shutdown", "delete_last", "stop_playback", "stop_speaking"]


class SampleCommand(TypedDict):
    """A collection operation referring to an individual recording."""
    command: Literal["delete_sample", "play"]
    name: str


class AdjustThreshold(TypedDict):
    """A requested adjustment to the running wake detector threshold."""
    command: Literal["adjust_threshold"]
    increase: bool


class WaitingChime(TypedDict):
    """A request-scoped cue tied to an active listening turn."""
    command: Literal["waiting_chime"]
    id: int
    reason: str


class CalendarView(TypedDict):
    """Correlate a keyboard calendar query with its selected date."""
    command: Literal["calendar_view"]
    request: int
    date: str


class NtfySettings(TypedDict):
    """Correlate a settings action with the selected person's stable ID."""
    command: Literal["ntfy_settings"]
    request: int
    action: str
    person_id: str


WorkerCommand: TypeAlias = Control | SampleCommand | AdjustThreshold | WaitingChime | CalendarView | NtfySettings

_EMIT_LOCK = threading.Lock()
_FIELDS: dict[str, dict[str, type]] = {
    "list": {}, "start": {}, "stop": {}, "shutdown": {},
    "delete_last": {}, "stop_playback": {}, "stop_speaking": {},
    "delete_sample": {"name": str}, "play": {"name": str},
    "adjust_threshold": {"increase": bool},
    "waiting_chime": {"id": int, "reason": str},
    "ntfy_settings": {"request": int, "action": str, "person_id": str},
    "calendar_view": {"request": int, "date": str},
}


def decode_command(line: str) -> WorkerCommand:
    """Parse a single terminal JSON record and reject an unsupported command."""
    message: object = json.loads(line)
    if not isinstance(message, dict) or type(message.get("command")) is not str:
        raise ValueError("Expected a command object")
    fields = _FIELDS.get(message["command"])
    if fields is None:
        raise ValueError("Unknown command")
    for key, expected in fields.items():
        value = message.get(key)
        if type(value) is not expected or (isinstance(value, int) and not 0 <= value < 2**64):
            raise ValueError(f"Invalid field {key!r} in {message['command']}")
    return cast(WorkerCommand, message)


def emit(event: str, **fields: object) -> None:
    """Serialize one JSON event under the output lock so concurrent publishers cannot interleave bytes."""
    with _EMIT_LOCK:
        print(json.dumps({"event": event, **fields}, ensure_ascii=False, allow_nan=False), flush=True)


def read_commands(source: TextIO, commands: Queue[WorkerCommand],
                  calendar: Callable[[CalendarView], object],
                  ntfy: Callable[[NtfySettings], object]) -> None:
    """Read newline-delimited input, dispatch panel requests and queue device controls for the capture loop."""
    for line in source:
        try:
            message = decode_command(line)
        except ValueError as error:
            print(f"Invalid command: {error}", file=sys.stderr, flush=True)
            break
        if message["command"] == "calendar_view":
            calendar(message)
        elif message["command"] == "ntfy_settings":
            ntfy(message)
        else:
            commands.put(message)
            if message["command"] == "shutdown":
                return
    commands.put({"command": "shutdown"})

def start_input(commands: Queue[WorkerCommand], calendar: Callable[[CalendarView], object],
                ntfy: Callable[[NtfySettings], object]) -> None:
    """Start the terminal reader thread and leave capture on its owning thread."""
    threading.Thread(target=read_commands, args=(sys.stdin, commands, calendar, ntfy),
                     name="worker-commands", daemon=True).start()
