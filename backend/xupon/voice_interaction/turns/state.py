"""State and timings for a single active turn."""

import asyncio
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from xupon.conversation.ports import HistoryItem, InputSource
from xupon.storage.telemetry import record_metrics


class Metrics:
    """Record turn-relative timing without retaining speech, text or credentials."""

    def __init__(
        self,
        turn_id: int,
        path: str | Path,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Capture the monotonic start and bind the append-only metrics destination."""
        self.id, self.path, self.clock = turn_id, path, clock
        self.start = clock()
        self.marks: dict[str, float] = {}
        self.lock = threading.Lock()
        self.written = False

    def mark(self, name: str, replace: bool = False) -> None:
        """Record elapsed milliseconds once unless the caller requests replacement."""
        with self.lock:
            if replace or name not in self.marks:
                self.marks[name] = round((self.clock() - self.start) * 1000, 2)

    def finish(self, outcome: str) -> None:
        """Append one terminal outcome and its measured latency, tolerating an unavailable metrics file."""
        with self.lock:
            if self.written:
                return
            self.written = True
            marks = self.marks.copy()
            latency: float | None = None
            row: dict[str, object] = dict(
                turn_id=self.id, outcome=outcome, marks_ms=marks
            )
            if "reply_started" in self.marks and "last_user_speech" in self.marks:
                latency = round(
                    self.marks["reply_started"] - self.marks["last_user_speech"], 2
                )
                row["response_latency_ms"] = latency
        if record_metrics(self.id, outcome, marks, latency):
            return
        try:
            path = Path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass  # Telemetry must keep audio flowing and omit transcript text and credentials.


@dataclass
class Turn:
    """Keep one reply's text, audio tasks, completion signals and memory ownership together."""

    id: int
    question: str
    history: list[HistoryItem]
    metrics: Metrics
    suppressed: bool = False
    cancelled: bool = False
    text: str = ""
    preset_committed: bool = False
    research_failed: bool = False
    response_finished: bool = False
    research_started: asyncio.Event = field(default_factory=asyncio.Event)
    research_found: asyncio.Event = field(default_factory=asyncio.Event)
    found_task: asyncio.Task[None] | None = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    audio_tasks: set[asyncio.Task[None] | asyncio.Task[bool]] = field(
        default_factory=set
    )
    conversation_id: str = ""
    speaker: dict[str, object] | None = None
    clarify: bool = False
    waiting_allowed: asyncio.Event = field(default_factory=asyncio.Event)
    fast_text: bool = False
    local_reply: str = ""
    memory_token: str | None = None
    original_message: str | None = None
    source: InputSource = "stt"
