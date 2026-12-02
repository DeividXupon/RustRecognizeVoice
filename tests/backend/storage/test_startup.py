"""Check the storage supervisor's startup contract with disposable databases."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import CHECKOUT
from xupon.storage.database import Database
from xupon.storage.lifecycle import begin_run, installation_lock
from xupon.storage.migration import initialize


class StorageStartupTests(unittest.TestCase):
    """Exercise the same startup handshake that the terminal reads."""

    def setUp(self) -> None:
        """Create an isolated installation for each startup attempt."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(Path(directory.name))

    def start(self) -> subprocess.CompletedProcess[str]:
        """Start the supervisor, then stop it after the first reply."""
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "xupon.bootstrap.supervision",
                "new",
                "launch",
                "test",
                "--pipeline",
                "legacy",
            ],
            cwd=self.db.root,
            env={
                "PYTHONPATH": str(CHECKOUT / "backend"),
                "XUPON_ROOT": str(self.db.root),
            },
            input="stopped\n",
            text=True,
            capture_output=True,
            timeout=10,
        )

    def test_opens_format_five_and_preserves_routing_records(self) -> None:
        """Given a format-five installation with a routing record,
        When the supervisor upgrades the installation,
        Then startup opens format six and preserves the record and its index.

        Source: docs/engineering/storage.md#database
        """
        initialize(self.db)
        begin_run(self.db, "old", "launch", "test", "legacy")
        with self.db.transaction() as conn:
            conn.execute("DROP TRIGGER discard_request_content")
            for table in ("request_events", "request_turns", "requests"):
                conn.execute(f"DROP TABLE {table}")
            conn.execute("PRAGMA user_version = 5")
            conn.execute(
                "INSERT INTO turn_metrics(id,run_id,worker_turn_id,started_at) VALUES ('turn','old',1,1)"
            )
            conn.execute(
                "INSERT INTO routing_trace(turn_id,occurred_at,stage,routes) VALUES ('turn',1,'selected','[]')"
            )
        reply = self.start()
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertIn("ui_language", json.loads(reply.stdout))
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertIsNone(conn.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(
                conn.execute(
                    "SELECT stage FROM routing_trace INDEXED BY routing_trace_turn WHERE turn_id='turn'"
                ).fetchone()[0],
                "selected",
            )

    def test_reports_database_version_and_installation_lock(self) -> None:
        """Given a newer database format or a held installation lock,
        When a second supervisor starts,
        Then the terminal receives the specific failure and the database keeps its version.

        Source: contracts/terminal-worker.json
        """
        failures = json.loads(
            (CHECKOUT / "contracts/terminal-worker.json").read_text()
        )["storage_failures"]
        self.db.prepare()
        with self.db.transaction() as conn:
            conn.execute("PRAGMA user_version = 7")
        reply = self.start()
        self.assertNotEqual(reply.returncode, 0)
        self.assertEqual(json.loads(reply.stdout), failures["version"])
        with installation_lock(self.db):
            reply = self.start()
        self.assertNotEqual(reply.returncode, 0)
        self.assertEqual(json.loads(reply.stdout), failures["lock"])
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 7)
