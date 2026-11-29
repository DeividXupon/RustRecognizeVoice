"""Write bounded, structured diagnostics away from audio capture and provider threads."""

from __future__ import annotations

import json
import queue
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4

from xupon.storage.context import ensure_pending_session, ensure_turn
from xupon.storage.database import Database
from xupon.storage.provider_details import ProviderDetails
from xupon.storage.session_history import TopicSnapshot, save_topics

Write = Callable[[sqlite3.Connection], None]
_active: Runtime | None = None
turn: ContextVar[int | None] = ContextVar("diagnostic_turn", default=None)
tool: ContextVar[str | None] = ContextVar("diagnostic_tool", default=None)
step: ContextVar[int | None] = ContextVar("diagnostic_step", default=None)


class Runtime:
    """Drain a bounded queue of allowlisted records using short SQLite transactions."""

    def __init__(self, database: Database, run_id: str) -> None:
        """Start the diagnostics writer for an existing run."""
        self.database, self.id = database, run_id
        self.queue: queue.Queue[Write] = queue.Queue(maxsize=1024)
        self.stopped = threading.Event()
        self.dropped = 0
        self.thread = threading.Thread(
            target=self._run, name="xupon-telemetry", daemon=True
        )
        self.thread.start()

    def put(self, write: Write) -> None:
        """Keep capture responsive if storage temporarily stops accepting telemetry."""
        if self.stopped.is_set():
            return
        try:
            self.queue.put_nowait(write)
        except queue.Full:
            self.dropped += 1

    def _run(self) -> None:
        """Write up to 64 observations together and report drops once storage recovers."""
        reported_failure = False
        while not self.stopped.is_set() or not self.queue.empty():
            try:
                writes = [self.queue.get(timeout=0.1)]
            except queue.Empty:
                continue
            while len(writes) < 64:
                try:
                    writes.append(self.queue.get_nowait())
                except queue.Empty:
                    break
            try:
                with self.database.transaction() as conn:
                    for write in writes:
                        write(conn)
                    drops = self.dropped
                    if drops:
                        insert_log(
                            conn,
                            self.id,
                            None,
                            "storage",
                            "warning",
                            "telemetry_dropped",
                            f"{drops} diagnostic records dropped.",
                        )
                self.dropped = max(0, self.dropped - drops)
                reported_failure = False
            except (sqlite3.Error, OSError):
                self.dropped += len(writes)
                if not reported_failure:
                    print(
                        "Xupon diagnostics storage unavailable",
                        file=sys.stderr,
                        flush=True,
                    )
                    reported_failure = True

    def close(self) -> None:
        """Give queued diagnostics a bounded drain window during normal shutdown."""
        self.stopped.set()
        self.thread.join(timeout=2)


def active() -> Runtime | None:
    """Return the current process's diagnostics writer, if initialized."""
    return _active


def activate(runtime: Runtime | None) -> None:
    """Bind diagnostics for a listening worker."""
    global _active
    _active = runtime


def link(worker_turn_id: int) -> tuple[str, int] | None:
    """Identify a worker turn for another repository in the same process."""
    return (_active.id, worker_turn_id) if _active is not None else None


def record_session_summary(session: str, summary: str, notes: TopicSnapshot) -> None:
    """Queue the newest scoped topics while their conversation still owns the snapshot."""
    runtime = active()
    if runtime is None:
        return

    def write(conn: sqlite3.Connection) -> None:
        """Skip delayed snapshots after the conversation is reset or expires."""
        if ensure_pending_session(conn, session, time.time()):
            save_topics(conn, session, summary, notes)

    runtime.put(write)


@contextmanager
def in_turn(ident: int | None) -> Iterator[None]:
    """Attribute provider and tool activity to an originating voice request."""
    previous = turn.set(ident)
    try:
        yield
    finally:
        turn.reset(previous)


@contextmanager
def in_step(ident: int) -> Iterator[None]:
    """Attribute an execution to its ordered position in a routed batch."""
    previous = step.set(ident)
    try:
        yield
    finally:
        step.reset(previous)


def insert_log(
    conn: sqlite3.Connection,
    run_id: str | None,
    ident: str | None,
    component: str,
    severity: str,
    code: str,
    message: str,
) -> None:
    """Insert an Xupon-owned message and public diagnostic code."""
    conn.execute(
        "INSERT INTO runtime_logs VALUES (?,?,?,?,?,?,?,?)",
        (uuid4().hex, run_id, ident, time.time(), component, severity, code, message),
    )


def log(
    component: str,
    severity: str,
    code: str,
    message: str,
    worker_turn: int | None = None,
) -> None:
    """Record a structured message authored by the application."""
    runtime = active()
    if runtime is not None:

        def write(conn: sqlite3.Connection) -> None:
            """Attach the log to its parent turn when the event identified one."""
            ident = (
                ensure_turn(conn, runtime.id, worker_turn, time.time())
                if worker_turn is not None
                else None
            )
            insert_log(conn, runtime.id, ident, component, severity, code, message)

        runtime.put(write)


def record_metrics(
    worker_turn: int, outcome: str, marks: dict[str, float], latency: float | None
) -> bool:
    """Persist detailed streaming stages when running inside an installation."""
    runtime = active()
    if runtime is None:
        return False
    now = time.time()

    def write(conn: sqlite3.Connection) -> None:
        """Finish the turn and keep its high-resolution stages."""
        ident = ensure_turn(conn, runtime.id, worker_turn, now)
        conn.execute(
            """UPDATE turn_metrics SET finished_at=?,outcome=?,marks_ms=?,response_latency_ms=? WHERE id=?""",
            (now, outcome, json.dumps(marks), latency, ident),
        )
        conn.execute(
            "UPDATE wake_events SET recognized=COALESCE(recognized,0) WHERE turn_id=?",
            (ident,),
        )

    runtime.put(write)
    return True


def record_provider(
    provider: str,
    capability: str,
    model: str | None,
    started: float,
    duration_ms: float,
    outcome: str,
    error: str | None,
    usage: dict[str, int] | None,
    worker_turn: int | None,
    tool_ident: str | None,
    *,
    diagnostics: ProviderDetails | None = None,
) -> None:
    """Record numeric usage, application outcome and structured service evidence."""
    runtime = active()
    if runtime is None:
        return

    def write(conn: sqlite3.Connection) -> None:
        """Resolve durable parents before inserting the provider observation."""
        ident = (
            ensure_turn(conn, runtime.id, worker_turn, started)
            if worker_turn is not None
            else None
        )
        tool_ref = (
            tool_ident
            if tool_ident
            and conn.execute(
                "SELECT 1 FROM tool_executions WHERE id=? AND run_id=?",
                (tool_ident, runtime.id),
            ).fetchone()
            else None
        )
        conn.execute(
            """INSERT INTO provider_calls
            (id,run_id,turn_id,tool_id,occurred_at,provider,capability,model,duration_ms,outcome,error_code,usage,diagnostics)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                uuid4().hex,
                runtime.id,
                ident,
                tool_ref,
                started,
                provider,
                capability,
                model,
                duration_ms,
                outcome,
                error,
                json.dumps(usage) if usage else None,
                json.dumps(diagnostics) if diagnostics else None,
            ),
        )

    runtime.put(write)


def record_device(
    direction: str, device: str, state: str, downtime_ms: float | None = None
) -> None:
    """Record only device transitions and a bounded interface name."""
    runtime = active()
    if runtime is not None:
        now = time.time()

        def write(conn: sqlite3.Connection) -> None:
            """Append the observed transition."""
            conn.execute(
                "INSERT INTO audio_device_events VALUES (?,?,?,?,?,?,?)",
                (
                    uuid4().hex,
                    runtime.id,
                    now,
                    direction,
                    device[:160],
                    state,
                    downtime_ms,
                ),
            )

        runtime.put(write)
