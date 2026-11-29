"""Persist bounded topic snapshots separately from the expiring conversation transcript."""

import json
import sqlite3
import time
from typing import TypeAlias

from xupon.storage.database import Database

TopicSnapshot: TypeAlias = tuple[tuple[str, str | None, str], ...]


def track(
    conn: sqlite3.Connection,
    session: str,
    started: float,
    expires: float,
    turn_count: int,
) -> None:
    """Keep session dates in Unix seconds and count accepted turns from the active snapshot."""
    conn.execute(
        """INSERT INTO session_history(id,started_at,expires_at,turn_count) VALUES (?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET expires_at=excluded.expires_at,turn_count=excluded.turn_count""",
        (session, started, expires, turn_count),
    )


def save_topics(
    conn: sqlite3.Connection, session: str, summary: str, notes: TopicSnapshot
) -> None:
    """Store the displayed recap and the scoped notes needed to resume active routing."""
    conn.execute(
        """INSERT INTO session_history(id,started_at,expires_at,summary,topic_notes)
        SELECT id,started_at,expires_at,?,? FROM conversation_sessions WHERE id=?
        ON CONFLICT(id) DO UPDATE SET summary=excluded.summary,topic_notes=excluded.topic_notes""",
        (summary, json.dumps(notes, ensure_ascii=False), session),
    )


def load_topics(database: Database, session: str) -> TopicSnapshot:
    """Load valid notes for an active session, with empty recovery on unavailable storage."""
    try:
        with database.connect(readonly=True) as conn:
            row = conn.execute(
                """SELECT h.topic_notes FROM session_history h
                JOIN conversation_sessions s ON s.id=h.id
                WHERE h.id=? AND s.expires_at>?""",
                (session, time.time()),
            ).fetchone()
        entries = json.loads(row["topic_notes"]) if row else []
    except (ValueError, sqlite3.Error, OSError):
        return ()
    if not isinstance(entries, list):
        return ()
    return tuple(
        (entry[0], entry[1], entry[2])
        for entry in entries
        if isinstance(entry, list)
        and len(entry) == 3
        and isinstance(entry[0], str)
        and (entry[1] is None or isinstance(entry[1], str))
        and isinstance(entry[2], str)
    )
