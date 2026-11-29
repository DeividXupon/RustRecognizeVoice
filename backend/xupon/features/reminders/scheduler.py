"""Persist reminder jobs and track remote delivery, retries and cancellation."""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from datetime import time as wall_time
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message, regional
from xupon.features.calendar.events import EventInput
from xupon.features.calendar.sqlite_store import CalendarStore
from xupon.features.people.profiles import PeopleStore
from xupon.features.reminders.delivery import DeliveryError, ReminderDelivery
from xupon.voice_interaction.events import EventPublisher

ZONE = ZoneInfo(regional().timezone)
WINDOW = 3 * 86400 - 60


def reminder_times(day: str, hour: str, created_at: float) -> list[tuple[str, int]]:
    """Return future reminder slots and Unix due times; day offsets use local noon and hour offsets use elapsed time."""
    event_day = datetime.strptime(day, "%Y-%m-%d").date()
    zone = ZoneInfo(regional().timezone)
    created = datetime.fromtimestamp(created_at, zone)
    days = (event_day - created.date()).days
    result = []
    for offset in (8, 5, 3, 2, 1):
        if offset in (8, 5) and days <= offset:
            continue
        due = datetime.combine(
            event_day - timedelta(days=offset), wall_time(12), zone
        ).timestamp()
        if due > created_at:
            result.append((f"day-{offset}", int(due)))
    if hour:
        event_time = datetime.combine(event_day, wall_time.fromisoformat(hour), zone)
        # A three-hour lead is elapsed time even on a daylight-saving transition.
        due = event_time.timestamp() - 3 * 3600
        if due > created_at:
            result.append(("hour-3", int(due)))
    return result


def prepare_schema(connection: sqlite3.Connection) -> None:
    """Create durable reminder jobs and the index used to claim due work."""
    connection.execute("""CREATE TABLE IF NOT EXISTS calendar_reminders (
        sequence TEXT PRIMARY KEY, event_id TEXT NOT NULL, author_id TEXT NOT NULL,
        title TEXT NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL,
        slot TEXT NOT NULL, due_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', topic TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
        UNIQUE(event_id, slot))""")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS reminders_due ON calendar_reminders(status, due_at)"
    )


def enqueue(
    connection: sqlite3.Connection,
    event_id: str,
    item: EventInput,
    author: Mapping[str, str] | None,
    created_at: float,
    *,
    linked: bool = False,
) -> None:
    """Add deterministic per-event slots in the caller's transaction and skip unauthored events."""
    if not author:
        return
    for slot, due in reminder_times(item["data"], item["hora"], created_at):
        sequence = (
            "xupon-" + hashlib.sha256(f"{event_id}:{slot}".encode()).hexdigest()[:32]
        )
        values = (
            sequence,
            event_id,
            author["id"],
            item["titulo"],
            item["data"],
            item["hora"],
            slot,
            due,
        )
        if linked:
            connection.execute(
                """INSERT OR IGNORE INTO calendar_reminders
                (sequence,event_id,author_id,title,date,time,slot,due_at,event_key,person_id)
                VALUES (?,?,?,?,?,?,?,?,?,(SELECT id FROM people WHERE id=?))""",
                (*values, event_id, author["id"]),
            )
        else:
            connection.execute(
                """INSERT OR IGNORE INTO calendar_reminders
                (sequence,event_id,author_id,title,date,time,slot,due_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                values,
            )


def cancel_removed(connection: sqlite3.Connection) -> None:
    """Mark jobs whose event disappeared for cancellation, including jobs already sent to the provider."""
    connection.execute("""UPDATE calendar_reminders SET
        status=CASE WHEN status IN ('scheduled','sending','cancel_pending') THEN 'cancel_pending' ELSE 'cancelled' END,
        next_attempt=0 WHERE (event_id IS NULL OR event_id NOT IN (SELECT id FROM events))
        AND status IN ('queued','sending','scheduled','cancel_pending')""")


class ReminderScheduler:
    """Claim due jobs in SQLite, then perform network delivery outside the transaction."""

    def __init__(
        self,
        store: CalendarStore,
        people: PeopleStore,
        delivery: ReminderDelivery,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Bind delivery, profile lookup, persistent job storage and an epoch clock."""
        self.store, self.people, self.clock = store, people, clock
        self.delivery = delivery

    def tick(self) -> int:
        """Deliver or cancel eligible jobs and return the number of failures recorded during this pass."""
        now = self.clock()
        failures = 0
        profiles = {p["id"]: p for p in self.people.profiles()}
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cancel_removed(conn)
            conn.execute(
                "UPDATE calendar_reminders SET status='elapsed' WHERE status='scheduled' AND due_at<=?",
                (now,),
            )
            # Expire deliveries missed while the agent was offline to avoid sending a burst of
            # stale reminders on startup.
            conn.execute(
                "UPDATE calendar_reminders SET status='missed' WHERE status IN ('queued','sending') AND due_at<=?",
                (now,),
            )
            rows = [
                dict(r)
                for r in conn.execute(
                    """SELECT * FROM calendar_reminders
                WHERE next_attempt<=? AND (status='cancel_pending' OR
                (status IN ('queued','sending') AND due_at<=?)) ORDER BY due_at LIMIT 100""",
                    (now, now + WINDOW),
                )
            ]
            conn.commit()
        for row in rows:
            cancelling = row["status"] == "cancel_pending"
            profile = profiles.get(row["author_id"])
            if not cancelling and (
                not profile or profile["notifications"].get("status") != "confirmed"
            ):
                continue
            topic = (
                profile["notifications"]["topic"]
                if profile and not cancelling
                else row["topic"]
            )
            if not topic:
                continue
            # Keep the database claim short and release the transaction before network I/O.
            with self.store.connect() as conn:
                cursor = conn.execute(
                    """UPDATE calendar_reminders SET status=?,topic=?,next_attempt=?
                    WHERE sequence=? AND status=? AND next_attempt<=?""",
                    (
                        "cancel_pending" if cancelling else "sending",
                        topic,
                        now + 30,
                        row["sequence"],
                        row["status"],
                        now,
                    ),
                )
                conn.commit()
                if cursor.rowcount != 1:
                    continue
            try:
                if cancelling:
                    self.delivery.cancel(topic, row["sequence"])
                else:
                    date = datetime.strptime(row["date"], "%Y-%m-%d").strftime(
                        "%d/%m/%Y"
                    )
                    when = (
                        f"{date} às {row['time']}"
                        if row["time"]
                        else f"{date}, dia inteiro"
                    )
                    body = f"Lembrete do Xupon: {row['title']}. Evento em {when}."
                    if regional().ui_language == "en":
                        timing = f"at {row['time']}" if row["time"] else "all day"
                        body = f"Xupon reminder: {row['title']}. Event on {row['date']}, {timing}."
                    seconds_until_due = row["due_at"] - self.clock()
                    if seconds_until_due < 0:
                        with self.store.connect() as conn:
                            conn.execute(
                                "UPDATE calendar_reminders SET status='missed' WHERE sequence=? AND status='sending'",
                                (row["sequence"],),
                            )
                            conn.commit()
                        continue
                    self.delivery.schedule(
                        topic,
                        row["sequence"],
                        body,
                        message("ntfy.reminder_title"),
                        row["due_at"],
                        seconds_until_due >= 10,
                    )
                with self.store.connect() as conn:
                    conn.execute(
                        """UPDATE calendar_reminders SET status=?, next_attempt=0
                        WHERE sequence=? AND status=?""",
                        (
                            "cancelled" if cancelling else "scheduled",
                            row["sequence"],
                            "cancel_pending" if cancelling else "sending",
                        ),
                    )
                    conn.commit()
            except DeliveryError:
                failures += 1
                with self.store.connect() as conn:
                    conn.execute(
                        """UPDATE calendar_reminders SET attempts=attempts+1,next_attempt=?
                        WHERE sequence=?""",
                        (
                            self.clock() + min(300, 15 * 2 ** min(row["attempts"], 5)),
                            row["sequence"],
                        ),
                    )
                    conn.commit()
        return failures


class ReminderWorker:
    """Poll reminder delivery off the capture thread."""

    def __init__(self, emit: EventPublisher, scheduler: ReminderScheduler) -> None:
        """Start the periodic delivery thread with its shutdown signal."""
        self.scheduler = scheduler
        self.emit, self.stopped = emit, threading.Event()
        self.thread = threading.Thread(
            target=self._run, daemon=True, name="calendar-reminders"
        )
        self.thread.start()

    def _run(self) -> None:
        """Run delivery ticks and surface failures as local notices."""
        warned = False
        while not self.stopped.is_set():
            try:
                failed = self.scheduler.tick()
                if failed and not warned:
                    self.emit(
                        "notice", message=message("ntfy.unacknowledged"), error=False
                    )
                warned = bool(failed)
            except Exception:
                if not warned:
                    self.emit("notice", message=message("ntfy.retry"), error=False)
                    warned = True
            self.stopped.wait(15)

    def close(self) -> None:
        """Signal shutdown and allow the active scheduler pass to finish."""
        self.stopped.set()
        self.thread.join(timeout=0.2)
