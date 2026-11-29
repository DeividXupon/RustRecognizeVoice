"""Persist household identities and notification state with transactional updates."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast
from uuid import uuid4

from xupon.bootstrap.regional import message
from xupon.features.people.profiles import DIRECTORY, PeopleError, PeopleStore
from xupon.features.people.records import (
    NotificationState,
    Profile,
    SessionState,
    TestState,
    is_live_session,
)
from xupon.storage.context import ensure_pending_session
from xupon.storage.database import Database, current


def save_profile(conn: sqlite3.Connection, profile: Profile, body: str) -> None:
    """Replace one identity and its dependent enrollment records in the caller's transaction."""
    ident = profile["id"]
    verifier = profile.get("secret_verifier")
    conn.execute(
        """INSERT INTO people VALUES (?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET name=excluded.name,body=excluded.body,
        secret_verifier=excluded.secret_verifier""",
        (ident, profile["name"], body, json.dumps(verifier) if verifier else None),
    )
    conn.execute(
        "UPDATE speaker_identities SET person_id=NULL WHERE person_id=?", (ident,)
    )
    for speaker in profile["speaker_ids"]:
        row = conn.execute(
            "SELECT person_id FROM speaker_identities WHERE provider='elevenlabs' AND speaker_id=?",
            (speaker,),
        ).fetchone()
        if row and row[0] not in (None, ident):
            raise PeopleError("A speaker ID is assigned to more than one profile")
        conn.execute(
            """INSERT INTO speaker_identities(provider,speaker_id,person_id) VALUES ('elevenlabs',?,?)
            ON CONFLICT(provider,speaker_id) DO UPDATE SET person_id=excluded.person_id""",
            (speaker, ident),
        )
    conn.execute("DELETE FROM enrollment_recordings WHERE person_id=?", (ident,))
    for position, reading in enumerate(profile.get("readings", []), 1):
        conn.execute(
            "INSERT INTO enrollment_recordings VALUES (?,?,?,?)",
            (ident, position, reading["text"], reading["path"]),
        )
    state = profile["notifications"]
    conn.execute(
        "DELETE FROM notification_tests WHERE person_id=? AND topic<>?",
        (ident, state["topic"]),
    )
    conn.execute(
        """INSERT INTO notification_subscriptions VALUES (?,?,?,?,?)
        ON CONFLICT(person_id) DO UPDATE SET topic=excluded.topic,status=excluded.status,
        confirmed_at=excluded.confirmed_at,confirmation_source=excluded.confirmation_source""",
        (
            ident,
            state["topic"],
            state.get("status"),
            state.get("confirmed_at"),
            state.get("confirmation_source"),
        ),
    )


def save_test(conn: sqlite3.Connection, ident: str, record: TestState) -> None:
    """Persist the unsent or confirmed remote test without assigning a fake receipt."""
    existing = conn.execute(
        "SELECT test_id FROM notification_tests WHERE person_id=?", (ident,)
    ).fetchone()
    conn.execute(
        """INSERT INTO notification_tests (test_id,person_id,topic,status,scheduled_for,receipt_id)
        VALUES (?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET
        topic=excluded.topic,status=excluded.status,scheduled_for=excluded.scheduled_for,
        receipt_id=excluded.receipt_id""",
        (
            existing[0] if existing else uuid4().hex,
            ident,
            record["topic"],
            record.get("status"),
            record.get("scheduled_for"),
            record.get("test_id", ""),
        ),
    )


class SQLitePeopleStore(PeopleStore):
    """Provide the household behavior on the installation database and keep audio on disk."""

    def __init__(
        self, database: Database, clock: Callable[[], float] = time.time
    ) -> None:
        """Use per-thread transactions for operations nested inside registration or confirmation."""
        self.database = database
        self.directory = database.root / DIRECTORY
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.clock = clock
        self._local = threading.local()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        """Read from the enclosing write transaction when available."""
        conn = cast(sqlite3.Connection | None, getattr(self._local, "conn", None))
        if conn is not None:
            yield conn
        else:
            with self.database.connect(readonly=True) as reader:
                reader.execute("BEGIN")
                yield reader

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Serialize household updates and roll back dependent rows together."""
        if getattr(self._local, "conn", None) is not None:
            yield
            return
        files: set[Path] = set()
        try:
            with self.database.transaction() as conn:
                self._local.conn, self._local.enrollment = conn, files
                try:
                    yield
                finally:
                    del self._local.conn, self._local.enrollment
        except BaseException:
            for directory in files:
                shutil.rmtree(directory, ignore_errors=True)
            raise

    def write_profile(self, profile: Profile, body: str) -> None:
        """Write a profile and track new enrollment files until the SQL transaction commits."""
        with self.lock(), self._read() as conn:
            ident = profile["id"]
            if not conn.execute("SELECT 1 FROM people WHERE id=?", (ident,)).fetchone():
                for reading in profile.get("readings", []):
                    path = Path(reading["path"])
                    if len(path.parts) == 2 and path.parts[0].startswith(ident + "-"):
                        self._local.enrollment.add(self.directory / path.parent)
            save_profile(conn, profile, body)

    def _from_row(self, conn: sqlite3.Connection, row: sqlite3.Row) -> Profile:
        """Construct the existing identity contract from related tables."""
        ident = row["id"]
        speakers = conn.execute(
            "SELECT speaker_id FROM speaker_identities WHERE person_id=? AND provider='elevenlabs' ORDER BY speaker_id",
            (ident,),
        )
        readings = conn.execute(
            "SELECT text,path FROM enrollment_recordings WHERE person_id=? ORDER BY position",
            (ident,),
        )
        notifications = {
            key: row[key]
            for key in ("topic", "status", "confirmed_at", "confirmation_source")
            if row[key] is not None
        }
        value = {
            "id": ident,
            "name": row["name"],
            "version": 2,
            "speaker_ids": [speaker[0] for speaker in speakers],
            "notifications": notifications,
            "readings": [dict(reading) for reading in readings],
        }
        if row["secret_verifier"]:
            value["secret_verifier"] = json.loads(row["secret_verifier"])
        return cast(Profile, value)

    def profiles(self) -> list[Profile]:
        """Read a coherent inventory of enrolled identities."""
        with self._read() as conn:
            rows = conn.execute(
                """SELECT p.*,n.topic,n.status,n.confirmed_at,n.confirmation_source
                FROM people p JOIN notification_subscriptions n ON n.person_id=p.id ORDER BY p.id"""
            )
            return [self._from_row(conn, row) for row in rows]

    def read_profile(self, path: Path) -> tuple[Profile, str]:
        """Resolve the original profile path convention to its SQLite identity."""
        with self._read() as conn:
            row = conn.execute(
                """SELECT p.*,n.topic,n.status,n.confirmed_at,n.confirmation_source
                FROM people p JOIN notification_subscriptions n ON n.person_id=p.id WHERE p.id=?""",
                (path.stem,),
            ).fetchone()
            if row is None:
                raise PeopleError(
                    message("profiles.unable_to_read_a_registered_profile", spoken=True)
                )
            return self._from_row(conn, row), cast(str, row["body"])

    def notification_test(self, person_id: str) -> TestState:
        """Return the technical test only while its destination still matches."""
        with self._read() as conn:
            row = conn.execute(
                """SELECT t.topic,t.status,t.scheduled_for,t.receipt_id AS test_id
                FROM notification_tests t JOIN notification_subscriptions n
                ON t.person_id=n.person_id AND t.topic=n.topic WHERE n.person_id=?""",
                (person_id,),
            ).fetchone()
            return (
                cast(
                    TestState,
                    {key: row[key] for key in row.keys() if row[key] is not None},
                )
                if row
                else {}
            )

    def update_notification_state(
        self,
        person_id: str,
        update: Callable[[NotificationState, TestState], None],
    ) -> tuple[Profile, TestState]:
        """Commit a notification subscription and its associated test together."""
        with self.lock(), self._read() as conn:
            profile, body = self.read_profile(self.directory / f"{person_id}.md")
            topic = profile["notifications"]["topic"]
            test = self.notification_test(person_id) or TestState(topic=topic)
            original = test.copy()
            update(profile["notifications"], test)
            save_profile(conn, profile, body)
            if (
                test != original
                and test.get("topic") == profile["notifications"]["topic"]
            ):
                save_test(conn, person_id, test)
            return profile, test

    def session(
        self, session_id: str, update: Callable[[SessionState], object] | None = None
    ) -> SessionState:
        """Read the live identity request and commit changes only for a current session."""
        now = self.clock()
        with self.lock() if update is not None else self._read(), self._read() as conn:
            row = conn.execute(
                """SELECT p.payload FROM pending_identity_requests p JOIN conversation_sessions s ON s.id=p.session_id
                WHERE p.session_id=? AND p.expires_at>? AND s.expires_at>?""",
                (session_id, now, now),
            ).fetchone()
            payload: object = json.loads(row[0]) if row else None
            state = payload if is_live_session(payload, now) else SessionState()
            if update is not None and ensure_pending_session(conn, session_id, now):
                update(state)
                state["updated_at"] = now
                conn.execute(
                    """INSERT INTO pending_identity_requests VALUES (?,?,?)
                    ON CONFLICT(session_id) DO UPDATE SET payload=excluded.payload,expires_at=excluded.expires_at""",
                    (session_id, json.dumps(state), now + 86400),
                )
            return state


def installed_people() -> PeopleStore:
    """Use SQLite for an installation and retain the legacy store for explicit offline callers."""
    database = current()
    return SQLitePeopleStore(database) if database is not None else PeopleStore()
