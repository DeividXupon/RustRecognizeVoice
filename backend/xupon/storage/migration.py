"""Import an installation's durable data transactionally from its original stores."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from xupon.storage import context, schema
from xupon.storage.configuration import FIELDS, ensure_section, legacy_path, read_object
from xupon.storage.database import Database


class UnsupportedSchema(sqlite3.DatabaseError):
    """Identify a database format this build cannot safely open."""

    def __init__(self, found: int) -> None:
        """Retain both versions for the CLI and the supervisor's startup reply."""
        self.found = found
        self.supported = schema.VERSION
        super().__init__(
            f"Database format {found} is unsupported. This build supports formats 0 through {self.supported}."
        )


def initialize(database: Database) -> None:
    """Create or open the supported schema and import each installation exactly once."""
    database.prepare()
    with database.transaction() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if not 0 <= version <= schema.VERSION:
            raise UnsupportedSchema(version)
        if version == 0:
            for statement in (
                *schema.HOUSEHOLD,
                *schema.ACTIVITY,
                *schema.CONVERSATION,
            ):
                conn.execute(statement)
        if version < 2:
            for statement in schema.SESSION_HISTORY:
                conn.execute(statement)
        if version < 3:
            conn.execute(
                """ALTER TABLE session_history ADD COLUMN ended_at REAL
                CHECK (ended_at IS NULL OR ended_at BETWEEN started_at AND expires_at)"""
            )
        if version < 4:
            conn.execute("ALTER TABLE provider_calls ADD COLUMN diagnostics TEXT")
        if version < 5:
            for statement in schema.ROUTING_TRACE:
                conn.execute(statement)
        if version < 6:
            for statement in schema.REQUESTS:
                conn.execute(statement)
        for section in FIELDS:
            ensure_section(conn, database, section)
        if version == 0:
            _people(conn, database)
            _calendar(conn, database)
            _conversation(conn, database)
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("Inconsistent migrated installation")
            conn.execute(
                "INSERT INTO imports VALUES ('installation',?)", (time.time(),)
            )
        if version == 1:
            conn.execute(
                """INSERT INTO session_history(id,started_at,expires_at,turn_count)
                SELECT s.id,s.started_at,s.expires_at,count(t.id)
                FROM conversation_sessions s LEFT JOIN conversation_turns t ON t.session_id=s.id
                GROUP BY s.id"""
            )
        if version != schema.VERSION:
            conn.execute(f"PRAGMA user_version = {schema.VERSION}")


def _people(conn: sqlite3.Connection, database: Database) -> None:
    """Import private profiles and split confirmed subscriptions from test delivery state."""
    from xupon.features.people.profiles import DIRECTORY, PeopleStore, new_topic
    from xupon.features.people.records import is_test_state
    from xupon.features.people.sqlite_store import save_profile, save_test

    directory = database.root / DIRECTORY
    tests = read_object(directory / "notification-tests.json", optional=True)
    for path in sorted(directory.glob("*.md")):
        profile, body = PeopleStore.read_legacy_profile(path)
        ident = profile["id"]
        if profile["version"] == 1:
            profile["version"] = 2
            profile["notifications"] = {"topic": new_topic(ident)}
        for reading in profile.get("readings", []):
            target = Path(reading.get("path", ""))
            if (
                not target.parts
                or target.is_absolute()
                or ".." in target.parts
                or "text" not in reading
            ):
                raise ValueError("Invalid enrollment recording metadata")
        save_profile(conn, profile, body)
        test = tests.get(ident)
        if (
            is_test_state(test)
            and test.get("topic") == profile["notifications"]["topic"]
        ):
            save_test(conn, ident, test)
    identifiers = read_object(legacy_path(database, "speakers"), optional=True).get(
        "speaker_ids", []
    )
    if not isinstance(identifiers, list):
        raise ValueError("Invalid speaker IDs")
    for speaker in identifiers:
        if (
            not isinstance(speaker, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", speaker)
            or re.fullmatch(r"speaker_\d+", speaker)
        ):
            raise ValueError("Invalid speaker ID")
        conn.execute(
            """INSERT INTO speaker_identities (provider,speaker_id,enabled) VALUES ('elevenlabs',?,1)
            ON CONFLICT(provider,speaker_id) DO UPDATE SET enabled=1""",
            (speaker,),
        )


EVENT_FIELDS = ("id", "date", "time", "title", "description", "timezone", "created_at")
REMINDER_FIELDS = (
    "title",
    "date",
    "time",
    "slot",
    "due_at",
    "status",
    "topic",
    "attempts",
    "next_attempt",
)


def _calendar(conn: sqlite3.Connection, database: Database) -> None:
    """Preserve event ownership, remote reminders and regional cache across schema versions."""
    path = database.root / "data/calendar/calendar.sqlite3"
    if not path.is_file():
        return
    owners = {row[0] for row in conn.execute("SELECT id FROM people")}
    events: set[str] = set()
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "events" not in tables:
            raise ValueError("Invalid legacy calendar database")
        for original in source.execute("SELECT * FROM events"):
            record = dict(original)
            owner = record.get("author_id") or ""
            conn.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    *(record[key] for key in EVENT_FIELDS),
                    owner,
                    record.get("author_name") or "",
                    owner if owner in owners else None,
                ),
            )
            events.add(record["id"])
        if "calendar_reminders" in tables:
            for row in source.execute("SELECT * FROM calendar_reminders"):
                owner, event = row["author_id"], row["event_id"]
                conn.execute(
                    """INSERT INTO calendar_reminders
                    (sequence,event_id,event_key,author_id,person_id,title,date,time,slot,due_at,status,topic,attempts,next_attempt)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        row["sequence"],
                        event if event in events else None,
                        event,
                        owner,
                        owner if owner in owners else None,
                        *(row[key] for key in REMINDER_FIELDS),
                    ),
                )
        if "holidays" in tables:
            for row in source.execute("SELECT * FROM holidays"):
                try:
                    payload: object = json.loads(row["payload"])
                except (ValueError, TypeError):
                    continue
                if isinstance(payload, list):
                    payload = {
                        "source": "BrasilAPI",
                        "region": "BR",
                        "records": payload,
                    }
                if (
                    isinstance(payload, dict)
                    and isinstance(payload.get("source"), str)
                    and isinstance(payload.get("region"), str)
                ):
                    conn.execute(
                        "INSERT INTO holidays VALUES (?,?,?,?,?)",
                        (
                            payload["source"],
                            payload["region"],
                            row["year"],
                            row["fetched_at"],
                            json.dumps(payload),
                        ),
                    )


def _conversation(conn: sqlite3.Connection, database: Database) -> None:
    """Restore only the live legacy session and its valid identity requests."""
    from xupon.features.people.profiles import DIRECTORY
    from xupon.features.people.records import is_live_session

    config = read_object(legacy_path(database, "pipeline"), optional=True)
    value = config.get("conversation_file", "data/conversation.json")
    if not isinstance(value, str) or not value.strip():
        return
    file = database.root / Path(value).expanduser()
    try:
        snapshot = context.validate_snapshot(read_object(file))
    except (FileNotFoundError, ValueError, RecursionError):
        # A damaged or expired context never prevents the calendar and profiles from opening.
        return
    now = time.time()
    expires = snapshot["expires_at"]
    if expires is None or expires <= now:
        return
    context.save(conn, snapshot, now, {}, {}, set())
    ident = snapshot["session_id"]
    try:
        row = read_object(
            database.root / DIRECTORY / "pending.json", optional=True
        ).get(ident)
    except ValueError:
        return
    if is_live_session(row, now):
        conn.execute(
            "INSERT INTO pending_identity_requests VALUES (?,?,?)",
            (ident, json.dumps(row), row["updated_at"] + 86400),
        )
