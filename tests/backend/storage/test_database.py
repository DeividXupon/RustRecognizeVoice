"""Verify contended writes against a disposable installation database."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from xupon.storage.database import Database


class DatabaseTests(unittest.TestCase):
    """Exercise the SQLite transaction lock shared by independently scheduled writers."""

    def test_writer_waits_for_another_transaction_to_commit(self) -> None:
        """Given a writer holding the local database lock for over one second,
        When a second writer attempts a write transaction,
        Then its write succeeds exactly once after the first writer commits.

        Source: docs/engineering/storage.md#database
        """
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory))
            database.prepare()
            entering = Event()

            def write() -> None:
                """Reserve a separate transaction and record one append."""
                entering.set()
                with database.transaction() as conn:
                    conn.execute("INSERT INTO writes VALUES ('second')")

            with ThreadPoolExecutor(max_workers=1) as pool:
                with database.transaction() as conn:
                    conn.execute("CREATE TABLE writes (label TEXT)")
                    conn.execute("INSERT INTO writes VALUES ('first')")
                    pending = pool.submit(write)
                    self.assertTrue(entering.wait(2))
                    time.sleep(1.3)
                pending.result(timeout=5)
            with database.connect(readonly=True) as conn:
                rows = conn.execute(
                    "SELECT label FROM writes ORDER BY rowid"
                ).fetchall()
            self.assertEqual([row[0] for row in rows], ["first", "second"])
