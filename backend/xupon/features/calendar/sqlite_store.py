"""Own the calendar schema and commit event, reminder and holiday changes locally."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message, regional
from xupon.features.calendar.events import (
    CalendarCommand,
    CalendarError,
    EventInput,
    fold,
)
from xupon.features.calendar.holidays import Holiday, HolidaySource, holiday
from xupon.features.calendar.records import (
    CalendarCommit,
    CalendarEvent,
    CalendarResult,
)
from xupon.storage.database import current

DATABASE = Path("data/calendar/calendar.sqlite3")


class CalendarStore:
    """Own the SQLite transaction boundary for events, reminders and regional holiday caches."""

    def __init__(
        self, path: str | Path | None = None, clock: Callable[[], float] = time.time
    ) -> None:
        """Bind the database file and clock without opening a connection."""
        self.database = current() if path is None else None
        self.path = self.database.path if self.database else Path(path or DATABASE)
        self.clock = clock

    def routing_snapshot(self, limit: int = 40) -> dict[str, object]:
        """Return a bounded local inventory for the router, including a truncation or availability indicator."""
        if not self.path.exists():
            return {"events": [], "total": 0, "truncated": False}
        try:
            with closing(
                sqlite3.connect(
                    self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.15
                )
            ) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN")
                total = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
                columns = {row[1] for row in conn.execute("PRAGMA table_info(events)")}
                owner_columns = (
                    "author_id, author_name"
                    if {"author_id", "author_name"} <= columns
                    else "'' AS author_id, '' AS author_name"
                )
                rows = conn.execute(
                    "SELECT id, date, time, title, "
                    + owner_columns
                    + " FROM events ORDER BY date, time, created_at LIMIT ?",
                    (limit,),
                ).fetchall()
                return {
                    "events": [dict(row) for row in rows],
                    "total": total,
                    "truncated": total > limit,
                }
        except (OSError, sqlite3.Error):
            return {"unavailable": True}

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a private database and ensure older households have the current event and reminder schema."""
        try:
            if self.database is not None:
                with self.database.connect() as connection:
                    yield connection
                return
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.path.parent, 0o700)
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
            os.chmod(self.path, 0o600)
            connection = sqlite3.connect(self.path, timeout=1)
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("""CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, date TEXT NOT NULL, time TEXT NOT NULL,
                    title TEXT NOT NULL, description TEXT NOT NULL, timezone TEXT NOT NULL,
                    created_at TEXT NOT NULL, UNIQUE(date, time, title, description))""")
                connection.execute("""CREATE TABLE IF NOT EXISTS holidays (
                    year INTEGER PRIMARY KEY, fetched_at REAL NOT NULL, payload TEXT NOT NULL)""")
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(events)")
                }
                for column in ("author_id", "author_name"):
                    if column not in columns:
                        connection.execute(
                            f"ALTER TABLE events ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                        )
                from xupon.features.reminders.scheduler import prepare_schema

                prepare_schema(connection)
                yield connection
            finally:
                connection.close()
        except (OSError, sqlite3.Error) as error:
            raise CalendarError(message("calendar.storage", spoken=True)) from error

    def apply_and_read(
        self,
        args: CalendarCommand,
        author: dict[str, str] | None = None,
        *,
        on_commit: CalendarCommit | None = None,
    ) -> CalendarResult:
        """Apply one validated action and read the resulting calendar in the same transaction."""
        if args["acao"] in ("remover", "remover_todos") and (
            not isinstance(author, dict)
            or not isinstance(author.get("id"), str)
            or not re.fullmatch(r"[a-z][a-z0-9]{0,39}", author["id"])
            or not isinstance(author.get("name"), str)
            or not author["name"].strip()
        ):
            raise CalendarError(message("calendar.identity", spoken=True))
        timezone = regional().timezone
        status, affected, candidates = "view", None, []
        created_count = existing_count = removed_count = 0
        protected_count = 0
        with self.connect() as conn:
            # Select and delete in one transaction so another connection cannot change the matches
            # in between.
            conn.execute("BEGIN IMMEDIATE")
            if args["acao"] == "criar" or args["acao"] == "criar_lote":
                items: list[EventInput] = (
                    args["eventos"] if args["acao"] == "criar_lote" else [args]
                )
                for item in items:
                    event_id = str(uuid4())
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO events
                        (id, date, time, title, description, timezone, created_at, author_id, author_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            event_id,
                            item["data"],
                            item["hora"],
                            item["titulo"],
                            item["descricao"],
                            timezone,
                            datetime.fromtimestamp(
                                self.clock(), ZoneInfo(timezone)
                            ).isoformat(),
                            author["id"] if author else "",
                            author["name"] if author else "",
                        ),
                    )
                    created_count += int(cursor.rowcount == 1)
                    existing_count += int(cursor.rowcount == 0)
                    if cursor.rowcount == 1:
                        if self.database and author:
                            conn.execute(
                                "UPDATE events SET person_id=(SELECT id FROM people WHERE id=?) WHERE id=?",
                                (author["id"], event_id),
                            )
                        from xupon.features.reminders.scheduler import enqueue

                        enqueue(
                            conn,
                            event_id,
                            item,
                            author,
                            self.clock(),
                            linked=self.database is not None,
                        )
                if args["acao"] == "criar_lote":
                    status = "batch_created"
                else:
                    status = "created" if created_count else "existing"
                    affected = dict(
                        conn.execute(
                            "SELECT * FROM events WHERE date=? AND time=? AND title=? AND description=?",
                            (
                                args["data"],
                                args["hora"],
                                args["titulo"],
                                args["descricao"],
                            ),
                        ).fetchone()
                    )
            elif args["acao"] == "remover_todos":
                assert author is not None
                where, params = {
                    "agenda": ("", ()),
                    "dia": (" AND date=?", (args["data"],)),
                    "mes": (" AND substr(date, 1, 7)=?", (args["data"][:7],)),
                }[args["escopo"]]
                protected_count = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE author_id<>?" + where,
                    (author["id"], *params),
                ).fetchone()[0]
                removed_count = conn.execute(
                    "DELETE FROM events WHERE author_id=?" + where,
                    (author["id"], *params),
                ).rowcount
                status = "deleted_many" if removed_count else "empty_scope"
            elif args["acao"] == "remover":
                assert author is not None
                rows = conn.execute(
                    "SELECT * FROM events WHERE date=? ORDER BY time, created_at",
                    (args["data"],),
                ).fetchall()
                title = fold(args["titulo"])
                candidates = [
                    dict(row)
                    for row in rows
                    if (not args["id"] or row["id"] == args["id"])
                    and (not title or title in fold(row["title"]))
                    and (
                        not args["hora"]
                        or row["time"]
                        == ("" if args["hora"] == "dia inteiro" else args["hora"])
                    )
                ]
                matched = candidates
                candidates = [
                    row for row in matched if row["author_id"] == author["id"]
                ]
                if len(candidates) == 1:
                    affected = candidates.pop()
                    conn.execute("DELETE FROM events WHERE id=?", (affected["id"],))
                    status = "deleted"
                    removed_count = 1
                else:
                    status = (
                        "ambiguous"
                        if candidates
                        else (
                            "not_owned"
                            if any(row["author_id"] for row in matched)
                            else "unowned"
                        )
                        if matched
                        else "not_found"
                    )
            from xupon.features.reminders.scheduler import cancel_removed

            cancel_removed(conn)
            rows = conn.execute(
                "SELECT * FROM events WHERE date LIKE ? ORDER BY date, time, created_at",
                (args["data"][:7] + "-%",),
            ).fetchall()
            result: CalendarResult = {
                "events": [cast(CalendarEvent, dict(row)) for row in rows],
                "created": created_count > 0,
                "event_id": affected["id"] if affected else "",
                "status": status,
                "affected_event": cast(CalendarEvent | None, affected),
                "candidates": [cast(CalendarEvent, item) for item in candidates],
                "created_count": created_count,
                "existing_count": existing_count,
                "removed_count": removed_count,
                "scope": "" if args["acao"] == "criar_lote" else args.get("escopo", ""),
                "removal_author": author["name"] if author else "",
                "protected_count": protected_count,
            }
            if on_commit is not None:
                on_commit(conn, result)
            conn.commit()
        return result

    def cached_holidays(
        self, year: int, source: HolidaySource
    ) -> tuple[float, list[Holiday]] | None:
        """Read only a validated cache for the requested provider, region and year."""
        with self.connect() as conn:
            if self.database:
                row = conn.execute(
                    "SELECT fetched_at,payload FROM holidays WHERE source=? AND region=? AND year=?",
                    (source.name, source.region, year),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT fetched_at, payload FROM holidays WHERE year=?", (year,)
                ).fetchone()
        if row is None:
            return None
        try:
            payload: object = json.loads(row["payload"])
            if isinstance(payload, dict):
                if (payload.get("source"), payload.get("region")) != (
                    source.name,
                    source.region,
                ):
                    return None
                payload = payload.get("records")
            elif (source.name, source.region) != ("BrasilAPI", "BR"):
                # The original cache stored bare lists, all supplied by BrasilAPI.
                return None
            if not isinstance(payload, list) or len(payload) > 100:
                return None
            records = []
            for item in payload:
                if not isinstance(item, dict):
                    return None
                records.append(holiday(item.get("date"), item.get("name"), year))
            return float(row["fetched_at"]), sorted(
                records, key=lambda record: record["date"]
            )
        except (ValueError, TypeError, CalendarError):
            return None

    def save_holidays(
        self, year: int, source: HolidaySource, holidays: list[Holiday]
    ) -> None:
        """Replace the regional holiday cache after a successful provider response."""
        payload = {"region": source.region, "source": source.name, "records": holidays}
        with self.connect() as conn:
            if self.database:
                conn.execute(
                    "INSERT OR REPLACE INTO holidays(source,region,year,fetched_at,payload) VALUES (?,?,?,?,?)",
                    (
                        source.name,
                        source.region,
                        year,
                        time.time(),
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO holidays(year, fetched_at, payload) VALUES (?, ?, ?)",
                    (year, time.time(), json.dumps(payload, ensure_ascii=False)),
                )
            conn.commit()
