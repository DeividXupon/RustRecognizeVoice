"""Open private, short-lived SQLite connections for one installation."""

from __future__ import annotations

import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

DATABASE_PATH = Path("data/xupon.sqlite3")
# Journal checkpoints share the writer lock with memory, telemetry and the dashboard.
WRITE_LOCK_TIMEOUT_SECONDS = 5.0
_active: Database | None = None


class Database:
    """Identify the installation database without sharing connections between threads."""

    def __init__(self, root: Path) -> None:
        """Resolve installation-relative paths consistently across processes."""
        self.root = root.resolve()
        self.path = self.root / DATABASE_PATH

    @contextmanager
    def connect(self, *, readonly: bool = False) -> Iterator[sqlite3.Connection]:
        """Open one connection and always release its statements, locks and file handles."""
        uri = self.path.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        timeout = 1.0 if readonly else WRITE_LOCK_TIMEOUT_SECONDS
        with closing(sqlite3.connect(uri, uri=True, timeout=timeout)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if not readonly:
                conn.execute("PRAGMA secure_delete = ON")
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Reserve the write lock before a read-modify-write operation and roll back on failure."""
        with self.connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    def prepare(self) -> None:
        """Create the database privately and enable concurrent readers."""
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sys.platform == "win32":
            # The database inherits the ACL from the installation's data directory.
            if self.path.is_symlink():
                raise OSError("The installation database must not be a symbolic link")
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        else:
            fd = os.open(self.path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        with self.connect() as conn:
            if conn.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                raise sqlite3.OperationalError("Could not enable SQLite WAL")


def current() -> Database | None:
    """Return the database selected at the packaged or maintenance entry point."""
    return _active


def activate(database: Database | None) -> None:
    """Bind a process to the database after successful migration."""
    global _active
    _active = database


def select_existing(root: Path) -> None:
    """Point local maintenance tools at the installed preferences when present."""
    database = Database(root)
    if database.path.is_file():
        activate(database)
