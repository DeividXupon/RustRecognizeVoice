"""Project household records for the local panel without private credentials or recordings."""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import load_settings
from xupon.features.calendar.events import parse_date
from xupon.features.dashboard.activity import page_size
from xupon.features.people.profiles import profile_context
from xupon.storage.database import Database
from xupon.storage.lifecycle import RETENTION_SECONDS


def _offset(filters: Mapping[str, str]) -> int:
    """Validate a bounded page offset for the smaller household collections."""
    offset = int(filters.get("offset", "0"))
    if not 0 <= offset <= 1_000_000:
        raise ValueError("Invalid page offset")
    return offset


def conversation(database: Database, filters: Mapping[str, str]) -> dict[str, object]:
    """Return only unexpired conversation turns and their public sources."""
    now, limit, offset = time.time(), page_size(filters), _offset(filters)
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        session = conn.execute(
            "SELECT id,started_at,expires_at FROM conversation_sessions WHERE expires_at>? ORDER BY started_at DESC LIMIT 1",
            (now,),
        ).fetchone()
        if session is None:
            return {"session": None, "items": [], "next_offset": None}
        values = [
            dict(row)
            for row in conn.execute(
                """SELECT id,question,answer,interrupted,metrics_id FROM conversation_turns
            WHERE session_id=? ORDER BY position DESC LIMIT ? OFFSET ?""",
                (session["id"], limit + 1, offset),
            )
        ]
        items = values[:limit]
        for row in items:
            row["sources"] = [
                dict(link)
                for link in conn.execute(
                    """SELECT title,url,search_position FROM web_search_sources
                WHERE turn_id=? ORDER BY search_position,position LIMIT 100""",
                    (row["id"],),
                )
            ]
    return {
        "session": dict(session),
        "items": items,
        "next_offset": offset + limit if len(values) > limit else None,
    }


def sessions(database: Database, filters: Mapping[str, str]) -> dict[str, object]:
    """List recent sessions and their bounded recaps without copying old transcripts."""
    now, offset, limit = time.time(), _offset(filters), page_size(filters)
    with database.connect(readonly=True) as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """SELECT h.id,h.started_at,h.expires_at,h.ended_at,h.turn_count,h.summary,
                    EXISTS(SELECT 1 FROM conversation_sessions s
                        WHERE s.id=h.id AND s.expires_at>?) AS active
                FROM session_history h WHERE COALESCE(h.ended_at,h.expires_at)>?
                ORDER BY h.started_at DESC,h.id DESC LIMIT ? OFFSET ?""",
                (now, now - RETENTION_SECONDS, limit + 1, offset),
            )
        ]
    items = rows[:limit]
    for row in items:
        row["active"] = bool(row["active"])
    return {
        "items": items,
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def agenda(database: Database, filters: Mapping[str, str]) -> dict[str, object]:
    """Show the calendar and scheduled or historical reminder states for a local month."""
    limit, offset = page_size(filters), _offset(filters)
    month = filters.get("month") or datetime.now(
        ZoneInfo(load_settings().timezone)
    ).strftime("%Y-%m")
    parse_date(month + "-01")
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        rows = [
            dict(row)
            for row in conn.execute(
                """SELECT id,date,time,title,description,timezone,author_name FROM events WHERE date LIKE ?
            ORDER BY date,time,id LIMIT ? OFFSET ?""",
                (month + "-%", limit + 1, offset),
            )
        ]
        for row in rows[:limit]:
            row["reminders"] = [
                dict(job)
                for job in conn.execute(
                    """SELECT sequence,slot,due_at,status,attempts,next_attempt FROM calendar_reminders
                WHERE event_id=? ORDER BY due_at,sequence""",
                    (row["id"],),
                )
            ]
        cancelled = [
            dict(row)
            for row in conn.execute(
                """SELECT sequence,title,date,time,slot,due_at,status,attempts,next_attempt FROM calendar_reminders
            WHERE event_id IS NULL AND date LIKE ? ORDER BY due_at DESC,sequence LIMIT 100""",
                (month + "-%",),
            )
        ]
    return {
        "month": month,
        "items": rows[:limit],
        "cancelled": cancelled,
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def people(database: Database, filters: Mapping[str, str]) -> dict[str, object]:
    """Return profile context, enrollment counts and notification status without private identifiers."""
    offset, limit = _offset(filters), page_size(filters)
    with database.connect(readonly=True) as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """SELECT p.id,p.name,p.body,
            COALESCE(n.status,'not_configured') AS notification_status,n.confirmed_at,n.confirmation_source,
            t.status AS test_status,t.scheduled_for,
            (SELECT count(*) FROM speaker_identities s WHERE s.person_id=p.id) AS voices,
            (SELECT count(*) FROM enrollment_recordings r WHERE r.person_id=p.id) AS recordings
            FROM people p JOIN notification_subscriptions n ON n.person_id=p.id
            LEFT JOIN notification_tests t ON t.person_id=p.id AND t.topic=n.topic
            ORDER BY p.name,p.id LIMIT ? OFFSET ?""",
                (limit + 1, offset),
            )
        ]
    items = rows[:limit]
    for row in items:
        row["context"] = profile_context(row.pop("body"))
    return {
        "items": items,
        "next_offset": offset + limit if len(rows) > limit else None,
    }
