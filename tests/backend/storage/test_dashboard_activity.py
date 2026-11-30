"""Exercise dashboard filters against a synthetic installation database."""

import tempfile
import unittest
from pathlib import Path

from xupon.features.dashboard.activity import activity
from xupon.storage.database import Database
from xupon.storage.lifecycle import begin_run
from xupon.storage.migration import initialize
from xupon.storage.telemetry import insert_log


class DashboardActivityTests(unittest.TestCase):
    """Verify Activity queries through the public dashboard projection."""

    def test_activity_hides_generic_logs_before_pagination(self) -> None:
        """Given startup notices, a generic stderr warning and actionable logs,
        When Activity hides generic logs and loads one result per page,
        Then errors and specific warnings remain visible across pages.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = Database(Path(directory.name))
        initialize(db)
        begin_run(db, "demo", "demo", "fixture", "streaming")
        with db.transaction() as conn:
            for severity, code in (
                ("warning", "fixture_device_warning"),
                ("warning", "audio_host_stderr"),
                ("error", "worker_notice"),
                ("warning", "worker_notice"),
                ("warning", "worker_stderr"),
            ):
                insert_log(conn, "demo", None, "worker", severity, code, "Fixture")

        logs = {"kind": "log"}
        all_logs = activity(db, logs)["items"]
        assert isinstance(all_logs, list)
        self.assertEqual(len(all_logs), 6)
        filters = {**logs, "hide_generic_logs": "1", "limit": "1"}
        first = activity(db, filters)
        self.assertIsNotNone(first["next_cursor"])
        items = first["items"]
        assert isinstance(items, list)
        self.assertEqual(
            [(row["detail"], row["status"]) for row in items],
            [("worker_notice", "error")],
        )
        second = activity(db, {**filters, "cursor": str(first["next_cursor"])})
        items = second["items"]
        assert isinstance(items, list)
        self.assertEqual([row["detail"] for row in items], ["fixture_device_warning"])
        self.assertIsNone(second["next_cursor"])
