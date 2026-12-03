"""Persist request checkpoints and effect claims before allowing external mutation."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial

from xupon.conversation.ports import InputSource
from xupon.storage import telemetry
from xupon.storage.context import ensure_pending_session, ensure_turn
from xupon.storage.database import Database, current
from xupon.storage.request_effects import (
    commit_reserved_effect,
    mark_uncertain,
    read_effect,
    release_unacknowledged_claim,
    settle_effect,
)
from xupon.storage.request_lifecycle import (
    PendingRequest as PendingRequest,
    acknowledge_write,
    adopt_pending_turn,
    cancel_request,
    discard_session_content,
    read_history_owners,
    read_pending,
    rotate_request_scope,
)
from xupon.storage.request_privacy import (
    credential_values,
    private_topics,
    protect_payload,
)

JsonObject = Mapping[str, object]
TERMINAL_STATUSES = frozenset(
    {"completed", "partially_completed", "failed", "cancelled"}
)
_DECISIONS = frozenset(
    {"execute_tool", "respond", "clarify", "confirm", "replan", "finalize"}
)
_DETACHED_LIFETIME_S = 900


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """A stage observation, with elapsed milliseconds and an optional protected payload."""

    stage: str
    status: str
    iteration: int = 0
    payload: JsonObject | None = None
    duration_ms: float | None = None
    tool: str | None = None
    decision: str | None = None
    outcome: str | None = None
    retry_count: int | None = None


def _worker_binding() -> tuple[str | None, int | None]:
    """Capture the physical utterance before leaving the calling task."""
    runtime = telemetry.active()
    return (runtime.id if runtime else None), telemetry.turn.get()


def _live_session(
    conn: sqlite3.Connection, session_id: str | None, now: float
) -> str | None:
    """Link accepted session IDs, including a transcript snapshot still in flight."""
    if session_id and (
        ensure_pending_session(conn, session_id, now)
        or conn.execute(
            "SELECT 1 FROM conversation_sessions WHERE id=? AND expires_at>?",
            (session_id, now),
        ).fetchone()
    ):
        return session_id
    return None


def _link_turn(
    conn: sqlite3.Connection,
    request_id: str,
    turn_key: str | None,
    run_id: str | None,
    worker_turn: int | None,
    now: float,
) -> None:
    """Associate a voice turn with one request before its transcript finishes."""
    metrics_id = (
        ensure_turn(conn, run_id, worker_turn, now)
        if run_id is not None and worker_turn is not None
        else None
    )
    conn.execute(
        """INSERT INTO request_turns(request_id,position,metrics_id,turn_key)
        SELECT ?,COALESCE(MAX(position)+1,0),?,? FROM request_turns WHERE request_id=?""",
        (request_id, metrics_id, turn_key, request_id),
    )


class RequestJournal:
    """Use awaited, short transactions for request state and tool receipts."""

    def __init__(self, database: Database | None = None) -> None:
        """Use the initialized installation when available."""
        self.database = database if database is not None else current()
        self._credentials: tuple[str, ...] | None = None

    def _protect(
        self, payload: JsonObject, topics: tuple[str, ...]
    ) -> dict[str, object]:
        """Share one cache of credentials between model and journal projections."""
        if self._credentials is None:
            self._credentials = credential_values(self.database)
        return protect_payload(payload, self._credentials, topics)

    async def protect(self, payload: JsonObject) -> dict[str, object]:
        """Project bounded request data for a model without sending local secrets."""
        database = self.database

        def project() -> dict[str, object]:
            """Read the currently installed set of private notification topics."""
            topics: tuple[str, ...] = ()
            if database is not None:
                with database.connect(readonly=True) as conn:
                    topics = private_topics(conn)
            return self._protect(payload, topics)

        return await asyncio.to_thread(project)

    def _event(
        self,
        conn: sqlite3.Connection,
        request_id: str,
        point: Checkpoint,
        now: float,
        *,
        effect_key: str | None = None,
    ) -> bool:
        """Write one redacted observation. The effect key reserves one dispatch."""
        payload = None
        if (
            point.payload is not None
            and conn.execute(
                """SELECT 1 FROM requests r LEFT JOIN conversation_sessions s ON s.id=r.session_id
            WHERE r.id=? AND COALESCE(s.expires_at,r.content_expires_at)>?""",
                (request_id, now),
            ).fetchone()
        ):
            payload = json.dumps(
                self._protect(point.payload, private_topics(conn)),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        row = conn.execute(
            """INSERT INTO request_events
            (request_id,occurred_at,iteration,stage,status,duration_ms,decision,tool,
             outcome,retry_count,payload,effect_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT DO NOTHING""",
            (
                request_id,
                now,
                point.iteration,
                point.stage,
                point.status,
                point.duration_ms,
                point.decision,
                point.tool,
                point.outcome,
                point.retry_count,
                payload,
                effect_key,
            ),
        )
        return row.rowcount == 1

    async def create(
        self,
        request_id: str,
        *,
        session_id: str | None,
        owner: str,
        original_message: str,
        max_replans: int,
        turn_key: str | None = None,
        source: InputSource = "stt",
    ) -> None:
        """Persist admitted input and associate it with the triggering utterance."""
        database = self.database
        if database is None:
            return
        run_id, worker_turn = _worker_binding()

        def store() -> None:
            """Create the request, turn association and initial event atomically."""
            now = time.time()
            with database.transaction() as conn:
                session = _live_session(conn, session_id, now)
                conn.execute(
                    """INSERT INTO requests(id,session_id,run_id,owner,status,max_replans,
                    started_at,updated_at,content_expires_at) VALUES (?,?,?,?,'received',?,?,?,?)""",
                    (
                        request_id,
                        session,
                        run_id,
                        owner if session else "",
                        max_replans,
                        now,
                        now,
                        None if session else now + _DETACHED_LIFETIME_S,
                    ),
                )
                _link_turn(conn, request_id, turn_key, run_id, worker_turn, now)
                self._event(
                    conn,
                    request_id,
                    Checkpoint(
                        "input",
                        "received",
                        payload={"message": original_message, "source": source},
                    ),
                    now,
                )

        await acknowledge_write(store, lambda _: cancel_request(database, request_id))

    async def attach(
        self,
        request_id: str,
        *,
        message: str,
        turn_key: str | None = None,
        source: InputSource = "stt",
    ) -> None:
        """Consume an active pending snapshot and link the resuming utterance."""
        database = self.database
        if database is None:
            return
        run_id, worker_turn = _worker_binding()

        def store() -> None:
            """Make the resumed input visible once and reject a stale continuation."""
            now = time.time()
            with database.transaction() as conn:
                row = conn.execute(
                    """UPDATE requests SET run_id=?,status='received',updated_at=?
                    WHERE id=? AND status='awaiting_user' AND session_id IN
                    (SELECT id FROM conversation_sessions WHERE expires_at>?)""",
                    (run_id, now, request_id, now),
                )
                if row.rowcount != 1:
                    raise sqlite3.IntegrityError(
                        "Request is no longer waiting for a reply"
                    )
                _link_turn(conn, request_id, turn_key, run_id, worker_turn, now)
                self._event(
                    conn,
                    request_id,
                    Checkpoint(
                        "resumed_input",
                        "received",
                        payload={"message": message, "source": source},
                    ),
                    now,
                )

        await acknowledge_write(store, lambda _: cancel_request(database, request_id))

    async def record(
        self,
        request_id: str,
        stage: str,
        *,
        status: str,
        iteration: int = 0,
        payload: JsonObject | None = None,
        duration_ms: float | None = None,
        tool: str | None = None,
        replan_count: int | None = None,
        decision: str | None = None,
        outcome: str | None = None,
        retry_count: int | None = None,
    ) -> None:
        """Commit a checkpoint and its transition without reopening a closed request."""
        database = self.database
        if database is None:
            return
        if (
            decision is None
            and stage in {"policy", "evaluation"}
            and payload is not None
        ):
            selected = payload.get("decision")
            if isinstance(selected, str) and selected in _DECISIONS:
                decision = selected
        point = Checkpoint(
            stage,
            status,
            iteration,
            payload,
            duration_ms,
            tool,
            decision,
            outcome,
            retry_count,
        )

        def store() -> None:
            """Record the event only if the request still owns its lifecycle."""
            now = time.time()
            with database.transaction() as conn:
                row = conn.execute(
                    """UPDATE requests SET status=?,updated_at=?,finished_at=?,
                    replan_count=MAX(replan_count,COALESCE(?,replan_count))
                    WHERE id=? AND finished_at IS NULL""",
                    (
                        status,
                        now,
                        now if status in TERMINAL_STATUSES else None,
                        replan_count,
                        request_id,
                    ),
                )
                if row.rowcount:
                    if status in TERMINAL_STATUSES:
                        mark_uncertain(conn, request_id)
                    self._event(conn, request_id, point, now)

        await asyncio.to_thread(store)

    async def load_pending(self, session_id: str, owner: str) -> PendingRequest | None:
        """Read the owner's newest resumable snapshot within the live session."""
        database = self.database
        if database is None:
            return None

        return await asyncio.to_thread(read_pending, database, session_id, owner)

    async def history_owners(self, session_id: str) -> dict[str, str]:
        """Return transcript turn keys and their eligible local speaker scopes."""
        database = self.database
        if database is None:
            return {}

        return await asyncio.to_thread(read_history_owners, database, session_id)

    async def discard_session(self, session_id: str) -> None:
        """Discard protected content and pending work before a session reset completes."""
        database = self.database
        if database is not None:
            await asyncio.to_thread(discard_session_content, database, session_id)

    async def adopt(self, request_id: str, incoming_id: str) -> None:
        """Move a persisted follow-up to its prior request without duplicating its turn."""
        database = self.database
        if database is not None:
            await acknowledge_write(
                partial(adopt_pending_turn, database, request_id, incoming_id),
                lambda _: cancel_request(database, request_id),
            )

    async def rotate_request(
        self, request_id: str, old_session: str, new_session: str, *, turn_key: str
    ) -> None:
        """Keep the reset utterance and discard the other requests' private context."""
        database = self.database
        if database is not None:
            await acknowledge_write(
                partial(
                    rotate_request_scope,
                    database,
                    request_id,
                    old_session,
                    new_session,
                    turn_key,
                ),
                lambda _: cancel_request(database, request_id),
            )

    async def claim(
        self,
        request_id: str,
        effect_key: str,
        *,
        iteration: int,
        tool: str,
        arguments: JsonObject,
    ) -> bool:
        """Reserve one side effect or refuse a duplicate before calling the tool."""
        database = self.database
        if database is None:
            return True

        def store() -> bool:
            """Commit the receipt independently of transport telemetry."""
            now = time.time()
            with database.transaction() as conn:
                if not conn.execute(
                    "SELECT 1 FROM requests WHERE id=? AND status='executing'",
                    (request_id,),
                ).fetchone():
                    return False
                return self._event(
                    conn,
                    request_id,
                    Checkpoint(
                        "effect_claim",
                        "executing",
                        iteration,
                        {"arguments": arguments},
                        tool=tool,
                        outcome="running",
                    ),
                    now,
                    effect_key=effect_key,
                )

        return await acknowledge_write(
            store,
            partial(release_unacknowledged_claim, database, request_id, effect_key),
        )

    def commit_effect(
        self, conn: sqlite3.Connection, request_id: str, effect_key: str
    ) -> None:
        """Settle a reservation in the same SQLite transaction as its calendar edit."""
        if self.database is not None:
            commit_reserved_effect(conn, request_id, effect_key)

    async def finish_effect(
        self, request_id: str, effect_key: str, *, outcome: str
    ) -> None:
        """Settle an outstanding effect while preserving any atomic commit receipt."""
        database = self.database
        if database is not None:
            await asyncio.to_thread(
                settle_effect, database, request_id, effect_key, outcome
            )

    async def effect_outcome(self, request_id: str, effect_key: str) -> str | None:
        """Read a durable receipt without allowing the activity queue to affect it."""
        database = self.database
        if database is None:
            return None
        return await asyncio.to_thread(read_effect, database, request_id, effect_key)
