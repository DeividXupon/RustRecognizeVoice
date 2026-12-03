"""Apply request continuations, session resets, and cancellation in SQLite."""

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import TypeVar, cast

from xupon.conversation.ports import KEYBOARD_SCOPE
from xupon.storage.database import Database
from xupon.storage.request_effects import mark_uncertain

_T = TypeVar("_T")


@dataclass(frozen=True, slots=True)
class PendingRequest:
    """A scoped continuation with its original replan budget and saved snapshot."""

    request_id: str
    session_id: str
    max_replans: int
    replan_count: int
    payload: dict[str, object]


async def acknowledge_write(
    write: Callable[[], _T], on_cancel: Callable[[_T], None]
) -> _T:
    """Wait for the transaction to settle when cancellation prevents its receipt."""
    operation = asyncio.create_task(asyncio.to_thread(write))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        with suppress(sqlite3.Error, OSError):
            await asyncio.to_thread(on_cancel, await asyncio.shield(operation))
        raise


def cancel_request(database: Database, request_id: str) -> None:
    """Close a request whose newly written admission lost its awaiting task."""
    now = time.time()
    with database.transaction() as conn:
        row = conn.execute(
            """UPDATE requests SET status='cancelled',updated_at=?,finished_at=?
            WHERE id=? AND finished_at IS NULL""",
            (now, now, request_id),
        )
        if row.rowcount:
            mark_uncertain(conn, request_id)
            conn.execute(
                """INSERT INTO request_events(request_id,occurred_at,iteration,stage,status,outcome)
                VALUES (?,?,0,'interrupted','cancelled','cancelled')""",
                (request_id, now),
            )


def _scope_sql(alias: str) -> str:
    """Recognize older keyboard requests from their original worker turn."""
    return f"""CASE WHEN {alias}.owner='' AND EXISTS (
        SELECT 1 FROM request_turns rt JOIN turn_metrics m ON m.id=rt.metrics_id
        WHERE rt.request_id={alias}.id AND rt.position=0 AND m.trigger='text'
    ) THEN '{KEYBOARD_SCOPE}' ELSE {alias}.owner END"""


def adopt_pending_turn(database: Database, request_id: str, incoming_id: str) -> None:
    """Link a resolved utterance to its valid waiting request in one transaction."""
    now = time.time()
    with database.transaction() as conn:
        continuation = conn.execute(
            f"""SELECT incoming.run_id,pending.replan_count,{_scope_sql("incoming")} AS owner
            FROM requests incoming
            JOIN requests pending ON pending.id=? AND pending.id<>incoming.id
            JOIN conversation_sessions s ON s.id=pending.session_id AND s.id=incoming.session_id
            WHERE incoming.id=? AND {_scope_sql("incoming")}={_scope_sql("pending")} AND s.expires_at>?
              AND incoming.status='contextualizing' AND pending.status='awaiting_user'
              AND EXISTS (SELECT 1 FROM request_events e
                          WHERE e.request_id=incoming.id AND e.stage='resolved_context')
              AND NOT EXISTS (SELECT 1 FROM request_events e
                              WHERE e.request_id=incoming.id AND e.effect_key IS NOT NULL)""",
            (request_id, incoming_id, now),
        ).fetchone()
        if continuation is None:
            raise sqlite3.IntegrityError("Request continuation is stale")
        turn = conn.execute(
            """UPDATE request_turns SET request_id=?,position=(
                SELECT COALESCE(MAX(position)+1,0) FROM request_turns WHERE request_id=?
            ) WHERE request_id=?""",
            (request_id, request_id, incoming_id),
        )
        if turn.rowcount != 1:
            raise sqlite3.IntegrityError(
                "Continuation requires exactly one incoming turn"
            )
        conn.execute(
            """UPDATE request_events SET request_id=?,
            stage=CASE WHEN stage='input' THEN 'resumed_input' ELSE stage END,
            iteration=CASE WHEN iteration>0 THEN ? ELSE iteration END
            WHERE request_id=?""",
            (request_id, continuation["replan_count"] + 1, incoming_id),
        )
        conn.execute(
            "UPDATE requests SET run_id=?,owner=?,status='contextualizing',updated_at=? WHERE id=?",
            (continuation["run_id"], continuation["owner"], now, request_id),
        )
        conn.execute("DELETE FROM requests WHERE id=?", (incoming_id,))


def read_pending(
    database: Database, session_id: str, owner: str
) -> PendingRequest | None:
    """Load the newest protected continuation in the same speaker or keyboard scope."""
    with database.connect(readonly=True) as conn:
        row = conn.execute(
            f"""SELECT r.id,r.max_replans,r.replan_count,e.payload
            FROM requests r JOIN conversation_sessions s ON s.id=r.session_id
            JOIN request_events e ON e.request_id=r.id AND e.stage='awaiting_user'
            WHERE r.session_id=? AND {_scope_sql("r")}=? AND r.status='awaiting_user'
              AND s.expires_at>? ORDER BY r.updated_at DESC,e.id DESC LIMIT 1""",
            (session_id, owner, time.time()),
        ).fetchone()
    if row is None or row["payload"] is None:
        return None
    data = json.loads(row["payload"])
    if not isinstance(data, dict) or data.get("truncated") is True:
        return None
    return PendingRequest(
        row["id"],
        session_id,
        row["max_replans"],
        row["replan_count"],
        cast(dict[str, object], data),
    )


def _discard_scope(conn: sqlite3.Connection, session_id: str, now: float) -> None:
    """Remove a retired scope's content without deleting technical history."""
    conn.execute(
        """UPDATE request_events SET payload=NULL
            WHERE request_id IN (SELECT id FROM requests WHERE session_id=?)""",
        (session_id,),
    )
    conn.execute(
        """UPDATE requests SET session_id=NULL,owner='',content_expires_at=NULL,
            finished_at=CASE WHEN status='awaiting_user' THEN ? ELSE finished_at END,
            status=CASE WHEN status='awaiting_user' THEN 'cancelled' ELSE status END
            WHERE session_id=?""",
        (now, session_id),
    )


def discard_session_content(database: Database, session_id: str) -> None:
    """Detach an old session without deleting its technical history."""
    with database.transaction() as conn:
        _discard_scope(conn, session_id, time.time())


def rotate_request_scope(
    database: Database,
    request_id: str,
    old_session: str,
    new_session: str,
    turn_key: str,
) -> None:
    """Move the reset request to a fresh context before discarding its peers."""
    now = time.time()
    with database.transaction() as conn:
        scope = conn.execute(
            """SELECT s.expires_at FROM requests r JOIN conversation_sessions s ON s.id=r.session_id
            WHERE r.id=? AND r.session_id=? AND r.finished_at IS NULL AND s.expires_at>?""",
            (request_id, old_session, now),
        ).fetchone()
        if scope is None or not turn_key:
            raise sqlite3.IntegrityError("Request reset does not own its session")
        conn.execute(
            "INSERT INTO conversation_sessions(id,started_at,expires_at) VALUES (?,?,?)",
            (new_session, now, scope["expires_at"]),
        )
        attached = conn.execute(
            """UPDATE request_turns SET turn_key=? WHERE request_id=? AND position=(
                SELECT MAX(position) FROM request_turns WHERE request_id=?
            )""",
            (turn_key, request_id, request_id),
        )
        if attached.rowcount != 1:
            raise sqlite3.IntegrityError("Request reset requires an active utterance")
        conn.execute(
            "UPDATE requests SET session_id=?,updated_at=? WHERE id=?",
            (new_session, now, request_id),
        )
        _discard_scope(conn, old_session, now)


def read_history_owners(database: Database, session_id: str) -> dict[str, str]:
    """Read up to 25 turn keys and their local scopes from an active session."""
    with database.connect(readonly=True) as conn:
        return {
            row["turn_key"]: row["owner"]
            for row in conn.execute(
                """SELECT COALESCE(rt.turn_key,t.id) AS turn_key,
                    CASE WHEN m.trigger='text' AND r.owner='' THEN ? ELSE r.owner END AS owner
                FROM request_turns rt JOIN requests r ON r.id=rt.request_id
                JOIN conversation_sessions s ON s.id=r.session_id
                LEFT JOIN turn_metrics m ON m.id=rt.metrics_id
                LEFT JOIN conversation_turns t ON t.metrics_id=rt.metrics_id AND t.session_id=s.id
                WHERE r.session_id=? AND s.expires_at>?
                ORDER BY COALESCE(m.started_at,r.started_at) DESC,rt.position DESC LIMIT 25""",
                (KEYBOARD_SCOPE, session_id, time.time()),
            )
            if row["turn_key"] is not None
        }


def settle_interrupted(
    conn: sqlite3.Connection, now: float, run_id: str | None = None
) -> None:
    """Preserve suspended requests while sealing dispatched effects that cannot be replayed."""
    interrupted = conn.execute(
        """SELECT r.id,
          EXISTS(SELECT 1 FROM request_events e WHERE e.request_id=r.id AND e.effect_key IS NOT NULL
                 AND e.outcome IN ('committed','running','uncertain')) AS has_effect
        FROM requests r WHERE r.finished_at IS NULL AND (? IS NULL OR r.run_id=?)
          AND (r.status<>'awaiting_user' OR r.session_id IS NULL OR EXISTS (
                SELECT 1 FROM request_events e WHERE e.request_id=r.id AND e.outcome='running'
                  AND e.effect_key IS NOT NULL))""",
        (run_id, run_id),
    ).fetchall()
    for request in interrupted:
        request_id = request["id"]
        status = "partially_completed" if request["has_effect"] else "failed"
        mark_uncertain(conn, request_id)
        conn.execute(
            "UPDATE requests SET status=?,updated_at=?,finished_at=? WHERE id=?",
            (status, now, now, request_id),
        )
        conn.execute(
            """INSERT INTO request_events(request_id,occurred_at,iteration,stage,status,outcome)
            VALUES (?,?,0,'interrupted',?,'worker_exited')""",
            (request_id, now, status),
        )
