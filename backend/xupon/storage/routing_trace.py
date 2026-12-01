"""Persist the route decisions and actions observed during a voice turn."""

import json
import re
import sqlite3
import time
from collections.abc import Iterable
from typing import Literal

from xupon.storage import telemetry
from xupon.storage.context import ensure_turn

Stage = Literal[
    "decision",
    "context_retry",
    "validation",
    "recovery_started",
    "recovery_accepted",
    "fallback",
    "rejected",
    "clarification",
    "dispatch",
]
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,100}")


def trace(stage: Stage, routes: Iterable[str] = (), *, tool: str = "") -> None:
    """Queue route and function identifiers without carrying the evidence used to choose them."""
    runtime, turn = telemetry.active(), telemetry.turn.get()
    if runtime is None or turn is None:
        return
    at = time.time()
    paths = json.dumps([route for route in routes if IDENTIFIER.fullmatch(route)])
    name = tool if IDENTIFIER.fullmatch(tool) else None

    def write(conn: sqlite3.Connection) -> None:
        """Resolve the turn before appending the event in queue order."""
        ident = ensure_turn(conn, runtime.id, turn, at)
        conn.execute(
            "INSERT INTO routing_trace(turn_id,occurred_at,stage,routes,tool) VALUES (?,?,?,?,?)",
            (ident, at, stage, paths, name),
        )

    runtime.put(write)
