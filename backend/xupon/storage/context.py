"""Store expiring conversation snapshots and their per-turn web citations."""

from __future__ import annotations

import math
import re
import sqlite3
from typing import NamedTuple, TypedDict, TypeGuard

from xupon.features.research.citations import public_url
from xupon.storage.database import Database
from xupon.storage.session_history import track

SCHEMA_VERSION = 1
SESSION_ID = re.compile(r"[0-9a-f]{32}")


class Snapshot(TypedDict):
    """Validated legacy-compatible memory records with optional diagnostics references."""

    version: int
    session_id: str
    started_at: float | None
    expires_at: float | None
    records: list[dict[str, str]]


class Search(NamedTuple):
    """One completed search and its public citations, in the order given to the writer."""

    tool_id: str | None
    sources: tuple[tuple[str, str], ...]


_live_session: tuple[str, float, float] | None = None


def finite(value: object) -> TypeGuard[float]:
    """Require a finite JSON number, excluding boolean values."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def validate_snapshot(data: object) -> Snapshot:
    """Validate normalized and legacy context without modifying its source."""
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != SCHEMA_VERSION
    ):
        raise ValueError("Invalid conversation version")
    session, started, expires = (
        data.get("session_id"),
        data.get("started_at"),
        data.get("expires_at"),
    )
    records = data.get("records")
    if not isinstance(records, list) or not isinstance(session, str):
        raise ValueError("Invalid conversation")
    if session == "":
        if records or started is not None or expires is not None:
            raise ValueError("Unexpected records for an empty conversation")
        return Snapshot(
            version=SCHEMA_VERSION,
            session_id="",
            started_at=None,
            expires_at=None,
            records=[],
        )
    if (
        not SESSION_ID.fullmatch(session)
        or not records
        or not finite(started)
        or not finite(expires)
        or not 0 <= started < expires
    ):
        raise ValueError("Invalid conversation lifetime")
    seen: set[str] = set()
    clean: list[dict[str, str]] = []
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("Invalid conversation turn")
        ident, question, answer = row.get("id"), row.get("question"), row.get("answer")
        if (
            not isinstance(ident, str)
            or not re.fullmatch(session + r":[0-9a-f]{32}", ident)
            or ident in seen
            or not isinstance(question, str)
            or not question.strip()
            or not isinstance(answer, str)
        ):
            raise ValueError("Invalid conversation turn")
        seen.add(ident)
        clean.append(dict(id=ident, question=question, answer=answer))
    return Snapshot(
        version=SCHEMA_VERSION,
        session_id=session,
        started_at=started,
        expires_at=expires,
        records=clean,
    )


def announce(snapshot: Snapshot) -> None:
    """Publish parent identity before the async writer commits its first turn."""
    global _live_session
    started, expires = snapshot["started_at"], snapshot["expires_at"]
    _live_session = (
        (snapshot["session_id"], started, expires)
        if started is not None and expires is not None
        else None
    )


def latest(snapshot: Snapshot) -> bool:
    """Prevent delayed snapshots from erasing an identity request in a newer session."""
    active = _live_session
    if active is None:
        return not snapshot["session_id"]
    return snapshot["session_id"] == active[0]


def ensure_pending_session(conn: sqlite3.Connection, ident: str, now: float) -> bool:
    """Admit a pending request even while the matching context snapshot is in flight."""
    active = _live_session
    if active is None or active[0] != ident or active[2] <= now:
        return False
    conn.execute("INSERT OR IGNORE INTO conversation_sessions VALUES (?,?,?)", active)
    return True


def turn_id(run_id: str, worker_turn_id: int) -> str:
    """Give each launch-local turn a stable identifier across asynchronous writers."""
    return f"{run_id}:{worker_turn_id}"


def ensure_turn(
    conn: sqlite3.Connection, run_id: str, worker_turn_id: int, now: float
) -> str:
    """Create a parent for events that arrive before the formal turn start."""
    ident = turn_id(run_id, worker_turn_id)
    conn.execute(
        """INSERT OR IGNORE INTO turn_metrics (id,run_id,worker_turn_id,started_at)
        VALUES (?,?,?,?)""",
        (ident, run_id, worker_turn_id, now),
    )
    return ident


def save(
    conn: sqlite3.Connection,
    snapshot: Snapshot,
    now: float,
    refs: dict[str, tuple[str, int]],
    searches: dict[str, tuple[Search, ...]],
    interrupted: set[str],
) -> None:
    """Advance or replace one active context without losing sources from previously saved turns."""
    session, started, expires = (
        snapshot["session_id"],
        snapshot["started_at"],
        snapshot["expires_at"],
    )
    active = (
        bool(session) and started is not None and expires is not None and expires > now
    )
    conn.execute(
        """UPDATE session_history SET ended_at=MAX(started_at,MIN(expires_at,?))
        WHERE ended_at IS NULL AND id IN (SELECT id FROM conversation_sessions WHERE id<>?)""",
        (now, session if active else ""),
    )
    if not active or started is None or expires is None:
        conn.execute("DELETE FROM conversation_sessions")
        return
    conn.execute("DELETE FROM conversation_sessions WHERE id<>?", (session,))
    conn.execute(
        """INSERT INTO conversation_sessions VALUES (?,?,?)
        ON CONFLICT(id) DO UPDATE SET expires_at=excluded.expires_at""",
        (session, started, expires),
    )
    track(conn, session, started, expires, len(snapshot["records"]))
    for position, row in enumerate(snapshot["records"]):
        ident = row["id"]
        ref = refs.get(ident)
        metrics = (
            ensure_turn(conn, *ref, now)
            if ref
            and conn.execute(
                "SELECT 1 FROM assistant_runs WHERE id=?", (ref[0],)
            ).fetchone()
            else None
        )
        conn.execute(
            """INSERT INTO conversation_turns VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET answer=excluded.answer, interrupted=MAX(interrupted,excluded.interrupted),
            metrics_id=COALESCE(excluded.metrics_id,metrics_id)""",
            (
                ident,
                session,
                position,
                row["question"],
                row["answer"],
                int(ident in interrupted),
                metrics,
            ),
        )
        for search_index, search in enumerate(searches.get(ident, ())):
            tool = search.tool_id
            if tool and ref and metrics:
                conn.execute(
                    """INSERT OR IGNORE INTO tool_executions
                    (id,run_id,turn_id,occurred_at,tool,duration_ms,outcome) VALUES (?,?,?,?,?,0,'running')""",
                    (tool, ref[0], metrics, now, "consultar_web"),
                )
            elif (
                tool
                and not conn.execute(
                    "SELECT 1 FROM tool_executions WHERE id=?", (tool,)
                ).fetchone()
            ):
                tool = None
            conn.executemany(
                """INSERT INTO web_search_sources VALUES (?,?,?,?,?,?)
                ON CONFLICT(turn_id,search_position,position) DO UPDATE SET tool_id=COALESCE(excluded.tool_id,tool_id)""",
                (
                    (ident, search_index, index, tool, title, url)
                    for index, (title, url) in enumerate(search.sources)
                ),
            )


def load(database: Database, now: float) -> Snapshot:
    """Restore the latest still-visible context for the conversation model."""
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        row = conn.execute(
            "SELECT * FROM conversation_sessions WHERE expires_at>? ORDER BY started_at DESC LIMIT 1",
            (now,),
        ).fetchone()
        if row:
            records = [
                dict(item)
                for item in conn.execute(
                    "SELECT id,question,answer FROM conversation_turns WHERE session_id=? ORDER BY position",
                    (row["id"],),
                )
            ]
            if records:
                return Snapshot(
                    version=SCHEMA_VERSION,
                    session_id=row["id"],
                    started_at=row["started_at"],
                    expires_at=row["expires_at"],
                    records=records,
                )
    return Snapshot(
        version=SCHEMA_VERSION,
        session_id="",
        started_at=None,
        expires_at=None,
        records=[],
    )


def search_sources(payload: object, tool_id: str | None) -> Search | None:
    """Extract bounded titles and validated HTTP(S) links from a completed search."""
    if not isinstance(payload, list):
        return None
    sources: list[tuple[str, str]] = []
    for item in payload[:10]:
        if isinstance(item, dict) and (url := public_url(item.get("url"))):
            title = item.get("title")
            if isinstance(title, str) and title.strip():
                sources.append((title.strip()[:300], url))
    return Search(tool_id, tuple(sources)) if sources else None
