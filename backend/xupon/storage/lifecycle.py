"""Manage the installation lease, worker runs and diagnostics retention."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager

from filelock import FileLock, Timeout

from xupon.storage.configuration import latest_revision
from xupon.storage.database import Database
from xupon.storage.request_lifecycle import settle_interrupted
from xupon.storage.telemetry import insert_log

RETENTION_SECONDS = 30 * 86400


class InstallationInUse(BlockingIOError):
    """Another process holds the exclusive installation lock."""


@contextmanager
def installation_lock(database: Database) -> Iterator[None]:
    """Serialize listening processes while allowing admin and read transactions."""
    directory = database.path.parent
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    path = directory / ".assistant.lock"
    if sys.platform == "win32":
        lock = FileLock(path, mode=0o600)
        try:
            lock.acquire(timeout=0)
        except Timeout as error:
            raise InstallationInUse("The installation lock is already held") from error
        try:
            yield
        finally:
            lock.release()
        return

    import fcntl

    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise InstallationInUse("The installation lock is already held") from error
        yield
    finally:
        os.close(fd)


def begin_run(
    database: Database, ident: str, launch: str, version: str, mode: str
) -> None:
    """Register one generation and retire stale runs only under the installation lease."""
    now = time.time()
    with database.transaction() as conn:
        conn.execute(
            "UPDATE assistant_runs SET finished_at=heartbeat_at,outcome='interrupted' WHERE finished_at IS NULL"
        )
        conn.execute(
            """UPDATE turn_metrics SET finished_at=?,outcome='interrupted'
            WHERE finished_at IS NULL""",
            (now,),
        )
        conn.execute(
            "UPDATE tool_executions SET outcome='uncertain',error_code='worker_exited' WHERE outcome='running'"
        )
        settle_interrupted(conn, now)
        revision = latest_revision(conn)
        conn.execute(
            """INSERT INTO assistant_runs(id,launch_id,version,mode,started_at,heartbeat_at,revision_id)
            VALUES (?,?,?,?,?,?,?)""",
            (ident, launch, version, mode, now, now, revision),
        )
        if revision is not None:
            conn.execute(
                """UPDATE settings_revisions SET state='superseded',completed_at=?
                WHERE id<>? AND state='applying'""",
                (now, revision),
            )
            conn.execute(
                """UPDATE settings_revisions SET state='applying',completed_at=NULL
                WHERE id=? AND state IN ('pending','failed')""",
                (revision,),
            )
        insert_log(
            conn,
            ident,
            None,
            "supervisor",
            "info",
            "worker_started",
            "Voice process started.",
        )


def attach_revision(database: Database, ident: str, revision: int | None) -> None:
    """Associate the revision actually loaded by the worker before it announces readiness."""
    with database.transaction() as conn:
        conn.execute(
            "UPDATE assistant_runs SET revision_id=? WHERE id=?", (revision, ident)
        )
        if revision is not None:
            conn.execute(
                """UPDATE settings_revisions SET state='superseded',completed_at=?
                WHERE id<? AND state='applying'""",
                (time.time(), revision),
            )
            conn.execute(
                """UPDATE settings_revisions SET state='applying',completed_at=NULL
                WHERE id=? AND state IN ('pending','failed')""",
                (revision,),
            )


def notify(database: Database, ident: str, event: str) -> None:
    """Apply a supervisor event, using the run identity to fence late acknowledgements."""
    now = time.time()
    with database.transaction() as conn:
        if event == "heartbeat":
            conn.execute(
                "UPDATE assistant_runs SET heartbeat_at=? WHERE id=? AND finished_at IS NULL",
                (now, ident),
            )
            return
        if event == "ready":
            cursor = conn.execute(
                """UPDATE assistant_runs SET outcome='ready',heartbeat_at=?
                WHERE id=? AND finished_at IS NULL AND outcome='starting'""",
                (now, ident),
            )
            if not cursor.rowcount:
                return
            conn.execute(
                """UPDATE settings_revisions SET state='applied',completed_at=?
                WHERE state='applying' AND id=(SELECT revision_id FROM assistant_runs WHERE id=?)""",
                (now, ident),
            )
            insert_log(
                conn,
                ident,
                None,
                "supervisor",
                "info",
                "worker_ready",
                "Voice process is ready.",
            )
        elif event == "unready":
            conn.execute(
                "UPDATE assistant_runs SET outcome='degraded' WHERE id=? AND finished_at IS NULL",
                (ident,),
            )
            conn.execute(
                """UPDATE settings_revisions SET state='failed',completed_at=?
                WHERE state='applying' AND id=(SELECT revision_id FROM assistant_runs WHERE id=?)""",
                (now, ident),
            )
        elif event in ("failed", "stopped"):
            cursor = conn.execute(
                """UPDATE assistant_runs SET outcome=?,finished_at=?,heartbeat_at=?
                WHERE id=? AND finished_at IS NULL""",
                (event, now, now, ident),
            )
            if not cursor.rowcount:
                return
            conn.execute(
                """UPDATE settings_revisions SET state='failed',completed_at=?
                WHERE state='applying' AND id=(SELECT revision_id FROM assistant_runs WHERE id=?)""",
                (now, ident),
            )
            conn.execute(
                """UPDATE turn_metrics SET finished_at=?,outcome='interrupted'
                WHERE run_id=? AND finished_at IS NULL""",
                (now, ident),
            )
            conn.execute(
                """UPDATE tool_executions SET outcome='uncertain',error_code='worker_exited'
                WHERE run_id=? AND outcome='running'""",
                (ident,),
            )
            settle_interrupted(conn, now, ident)
            insert_log(
                conn,
                ident,
                None,
                "supervisor",
                "error" if event == "failed" else "info",
                f"worker_{event}",
                "Voice process failed."
                if event == "failed"
                else "Voice process stopped.",
            )
        elif event == "stderr":
            insert_log(
                conn,
                ident,
                None,
                "worker",
                "warning",
                "worker_stderr",
                "Voice process reported diagnostic output.",
            )
        elif event == "protocol":
            insert_log(
                conn,
                ident,
                None,
                "terminal",
                "error",
                "worker_protocol",
                "The terminal could not decode a voice process event.",
            )


def collect_expired(database: Database) -> None:
    """Purge old technical data and expired private context in the database."""
    now = time.time()
    limit = now - RETENTION_SECONDS
    with database.transaction() as conn:
        conn.execute("DELETE FROM conversation_sessions WHERE expires_at<=?", (now,))
        conn.execute(
            "DELETE FROM session_history WHERE COALESCE(ended_at,expires_at)<=?",
            (limit,),
        )
        conn.execute(
            "DELETE FROM pending_identity_requests WHERE expires_at<=?", (now,)
        )
        conn.execute("DELETE FROM assistant_runs WHERE finished_at<?", (limit,))
        for table in (
            "runtime_logs",
            "provider_calls",
            "tool_executions",
            "wake_events",
            "audio_device_events",
        ):
            conn.execute(f"DELETE FROM {table} WHERE occurred_at<?", (limit,))
        conn.execute("DELETE FROM turn_metrics WHERE finished_at<?", (limit,))
        conn.execute(
            """UPDATE request_events SET payload=NULL WHERE request_id IN
            (SELECT id FROM requests WHERE content_expires_at<=?)""",
            (now,),
        )
        conn.execute(
            "UPDATE requests SET content_expires_at=NULL WHERE content_expires_at<=?",
            (now,),
        )
        conn.execute("DELETE FROM requests WHERE finished_at<?", (limit,))
        conn.execute(
            """DELETE FROM settings_revisions WHERE completed_at<?
            AND id<>(SELECT max(id) FROM settings_revisions)""",
            (limit,),
        )
