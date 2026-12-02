"""Verify crash-safe request checkpoints against a disposable SQLite installation."""

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from xupon.features.dashboard.activity import turn_details
from xupon.features.dashboard.settings import InputError, save as save_settings
from xupon.storage import configuration, telemetry
from xupon.storage.database import Database, activate
from xupon.storage.lifecycle import begin_run, collect_expired
from xupon.storage.migration import initialize
from xupon.storage.requests import RequestJournal


class RequestJournalTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the same transactions the installed request orchestrator uses."""

    def setUp(self) -> None:
        """Create an installation with one live conversation and a private diagnostics queue."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name))
        initialize(self.db)
        now = time.time()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_sessions VALUES ('session',?,?)",
                (now - 10, now + 60),
            )
        begin_run(self.db, "run", "launch", "fixture", "streaming")
        runtime = telemetry.Runtime(self.db, "run")
        telemetry.activate(runtime)
        self.addCleanup(telemetry.activate, None)
        self.addCleanup(runtime.close)
        self.journal = RequestJournal(self.db)

    async def create(self, ident: str, *, worker_turn: int = 1) -> None:
        """Persist an admitted synthetic utterance with its voice-turn identifier."""
        with telemetry.in_turn(worker_turn):
            await self.journal.create(
                ident,
                session_id="session",
                owner="synthetic-speaker",
                original_message="Preserve the original words, please.",
                max_replans=3,
                turn_key=f"session:{worker_turn}",
            )

    async def test_journal_resumes_pending_and_exposes_only_diagnostics(self) -> None:
        """Given a request awaiting clarification, When its speaker resumes it,
        Then both utterances share the request and Activity exposes only metadata.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("request")
        await self.journal.record(
            "request",
            "policy",
            status="deciding",
            iteration=1,
            payload={"decision": "clarify", "reason": "Private synthetic details"},
        )
        await self.journal.record(
            "request",
            "awaiting_user",
            status="awaiting_user",
            iteration=1,
            payload={"kind": "clarify", "question": "Which address?"},
        )
        begin_run(self.db, "next", "next-launch", "fixture", "streaming")
        runtime = telemetry.Runtime(self.db, "next")
        telemetry.activate(runtime)
        self.addCleanup(runtime.close)
        self.assertIsNone(await self.journal.load_pending("session", "another-speaker"))
        pending = await self.journal.load_pending("session", "synthetic-speaker")
        assert pending is not None
        self.assertEqual(
            (pending.request_id, pending.max_replans, pending.payload["kind"]),
            ("request", 3, "clarify"),
        )
        with telemetry.in_turn(2):
            await self.journal.attach(
                "request", message="Synthetic street", turn_key="session:2"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            await self.journal.attach("request", message="Late duplicate")
        await self.journal.record(
            "request",
            "result",
            status="completed",
            iteration=1,
            payload={"message": "The answer"},
        )
        self.assertEqual(
            await self.journal.history_owners("session"),
            {"session:1": "synthetic-speaker", "session:2": "synthetic-speaker"},
        )
        with self.db.transaction() as conn:
            conn.executemany(
                """INSERT INTO provider_calls(id,run_id,turn_id,occurred_at,provider,capability,
                duration_ms,outcome,usage) VALUES (?,?,?,?,'fixture','routing',1,'done',?)""",
                (
                    (
                        "first-call",
                        "run",
                        "run:1",
                        time.time(),
                        '{"totalTokenCount":3}',
                    ),
                    (
                        "resumed-call",
                        "next",
                        "next:2",
                        time.time(),
                        '{"totalTokenCount":4}',
                    ),
                ),
            )
        first, resumed = turn_details(self.db, "run:1"), turn_details(self.db, "next:2")
        assert first is not None and resumed is not None
        self.assertEqual(first["request"], resumed["request"])
        request_data = json.dumps(first["request"])
        self.assertIn("clarify", request_data)
        self.assertEqual(json.loads(request_data)["usage"], {"totalTokenCount": 7})
        for private in (
            "Private synthetic details",
            "Synthetic street",
            "synthetic-speaker",
            "The answer",
        ):
            self.assertNotIn(private, request_data)

    async def test_atomic_effect_and_unknown_dispatch_survive_worker_restart(
        self,
    ) -> None:
        """Given an atomically committed edit and another claim in flight,
        When the worker exits before settling the second action,
        Then committed and uncertain receipts survive and exclude duplicate execution.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("request")
        await self.journal.record(
            "request", "executing", status="executing", iteration=1
        )
        self.assertTrue(
            await self.journal.claim(
                "request",
                "one",
                iteration=1,
                tool="calendar",
                arguments={"title": "Fixture"},
            )
        )
        self.assertFalse(
            await self.journal.claim(
                "request",
                "one",
                iteration=1,
                tool="calendar",
                arguments={},
            )
        )
        with self.db.transaction() as conn:
            self.journal.commit_effect(conn, "request", "one")
        await self.journal.finish_effect("request", "one", outcome="uncertain")
        self.assertTrue(
            await self.journal.claim(
                "request",
                "two",
                iteration=2,
                tool="calendar",
                arguments={},
            )
        )
        await self.journal.finish_effect("request", "two", outcome="released")
        self.assertTrue(
            await self.journal.claim(
                "request",
                "two",
                iteration=3,
                tool="calendar",
                arguments={},
            )
        )
        begin_run(self.db, "next", "next-launch", "fixture", "streaming")
        self.assertEqual(
            await self.journal.effect_outcome("request", "one"), "committed"
        )
        self.assertEqual(
            await self.journal.effect_outcome("request", "two"), "uncertain"
        )
        self.assertFalse(
            await self.journal.claim(
                "request",
                "two",
                iteration=3,
                tool="calendar",
                arguments={},
            )
        )
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM requests").fetchone()[0],
                "partially_completed",
            )

    async def test_contextualized_followup_adopts_only_the_matching_pending_request(
        self,
    ) -> None:
        """Given a pending request and a newly grounded utterance,
        When adoption identifies the correct speaker after context resolution,
        Then SQLite moves the input and checkpoints once and keeps the original budget.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("pending")
        await self.journal.record(
            "pending",
            "awaiting_user",
            status="awaiting_user",
            replan_count=1,
            payload={"kind": "clarify"},
        )
        with telemetry.in_turn(2):
            await self.journal.create(
                "incoming",
                session_id="session",
                owner="synthetic-speaker",
                original_message="On Friday.",
                max_replans=0,
                turn_key="session:2",
            )
        await self.journal.record(
            "incoming", "contextualizing", status="contextualizing", iteration=1
        )
        with self.assertRaises(sqlite3.IntegrityError):
            await self.journal.adopt("pending", "incoming")
        await self.journal.record(
            "incoming",
            "resolved_context",
            status="contextualizing",
            iteration=1,
            payload={"resolved_message": "Schedule it on Friday."},
        )
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE requests SET owner='another-speaker' WHERE id='incoming'"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            await self.journal.adopt("pending", "incoming")
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE requests SET owner='synthetic-speaker' WHERE id='incoming'"
            )
        await self.journal.adopt("pending", "incoming")
        with self.assertRaises(sqlite3.IntegrityError):
            await self.journal.adopt("pending", "incoming")
        with self.db.connect(readonly=True) as conn:
            records = conn.execute(
                "SELECT id,status,max_replans,replan_count FROM requests"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in records], [("pending", "contextualizing", 3, 1)]
            )
            turns = conn.execute(
                "SELECT request_id,metrics_id FROM request_turns ORDER BY position"
            )
            self.assertEqual(
                [tuple(row) for row in turns],
                [("pending", "run:1"), ("pending", "run:2")],
            )
            stages = conn.execute(
                "SELECT request_id,stage,iteration FROM request_events ORDER BY id"
            )
            self.assertEqual(
                [tuple(row) for row in stages][-3:],
                [
                    ("pending", "resumed_input", 0),
                    ("pending", "contextualizing", 2),
                    ("pending", "resolved_context", 2),
                ],
            )

    async def test_credentials_are_redacted_and_context_expires_independently(
        self,
    ) -> None:
        """Given an active request with protected input and a waiting snapshot,
        When SQLite records its stages and subsequently expires the session,
        Then credentials remain excluded and only technical records survive.

        Source: docs/engineering/storage.md#request-journal
        """
        with patch.dict("os.environ", {"OPENAI_API_KEY": "synthetic-secret-value"}):
            await self.create("request")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO people(id,name,body) VALUES ('fixture','Example','')"
            )
            conn.execute(
                "INSERT INTO notification_subscriptions(person_id,topic) VALUES ('fixture','synthetic-private-topic')"
            )
        await self.journal.record(
            "request",
            "awaiting_user",
            status="awaiting_user",
            iteration=1,
            payload={
                "question": "Ask without storing synthetic-secret-value",
                "passphrase": "known-proof-fixture",
                "nested": {"api_key": "another-secret-value"},
                "spoken": "Topic synthetic-private-topic, spelling: synthetic spelling",
                "user_message": "A minha senha é segredo falado.",
            },
        )
        with self.db.connect(readonly=True) as conn:
            rows = [
                tuple(row)
                for row in conn.execute("SELECT stage,payload FROM request_events")
            ]
        self.assertEqual(
            json.loads(rows[0][1])["message"], "Preserve the original words, please."
        )
        self.assertIn("[REDACTED]", rows[1][1])
        for private in (
            "synthetic-secret-value",
            "known-proof-fixture",
            "another-secret-value",
            "synthetic-private-topic",
            "synthetic spelling",
            "segredo falado",
        ):
            self.assertNotIn(private, rows[1][1])
        with patch("xupon.storage.lifecycle.time.time", return_value=time.time() + 120):
            collect_expired(self.db)
        self.assertIsNone(
            await self.journal.load_pending("session", "synthetic-speaker")
        )
        with self.db.connect(readonly=True) as conn:
            request = conn.execute(
                "SELECT status,session_id,owner FROM requests"
            ).fetchone()
            self.assertEqual(tuple(request), ("cancelled", None, ""))
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM request_events WHERE payload IS NULL"
                ).fetchone()[0],
                2,
            )

    async def test_detached_request_keeps_temporary_payload_without_resuming(
        self,
    ) -> None:
        """Given an admitted utterance outside an active conversation,
        When its journal retains the input and expires the detached payload,
        Then its diagnostic metadata remains without a cross-session continuation.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.journal.create(
            "request",
            session_id=None,
            owner="",
            original_message="One fixture",
            max_replans=0,
        )
        await self.journal.record(
            "request", "result", status="completed", payload={"type": "response"}
        )
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM request_events WHERE payload IS NOT NULL"
                ).fetchone()[0],
                2,
            )
        with patch("xupon.storage.lifecycle.time.time", return_value=time.time() + 901):
            collect_expired(self.db)
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT count(*) FROM request_events WHERE payload IS NULL"
                ).fetchone()[0],
                2,
            )
        self.assertIsNone(await self.journal.load_pending("session", ""))

    async def test_effect_claim_reports_storage_failure(self) -> None:
        """Given an unavailable journal, When an effect needs a dispatch claim,
        Then the storage failure produces no authorization receipt.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("request")
        await self.journal.record("request", "executing", status="executing")
        with patch.object(
            self.db, "transaction", side_effect=sqlite3.OperationalError("fixture")
        ):
            with self.assertRaises(sqlite3.OperationalError):
                await self.journal.claim(
                    "request", "one", iteration=1, tool="calendar", arguments={}
                )
        self.assertIsNone(await self.journal.effect_outcome("request", "one"))

    async def test_reset_transfers_its_request_and_discards_the_old_scope(self) -> None:
        """Given a reset utterance and an older waiting request,
        When the reset rotates the active scope,
        Then SQLite moves only the reset turn and wipes the prior request's payload.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("pending")
        await self.journal.record(
            "pending",
            "awaiting_user",
            status="awaiting_user",
            payload={"kind": "clarify"},
        )
        await self.create("reset", worker_turn=2)
        await self.journal.rotate_request("reset", "session", "new", turn_key="new:2")
        self.assertEqual(await self.journal.history_owners("session"), {})
        self.assertEqual(
            await self.journal.history_owners("new"), {"new:2": "synthetic-speaker"}
        )
        self.assertIsNone(
            await self.journal.load_pending("session", "synthetic-speaker")
        )
        with self.db.connect(readonly=True) as conn:
            rows = conn.execute("SELECT id,session_id,status FROM requests ORDER BY id")
            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    ("pending", None, "cancelled"),
                    ("reset", "new", "received"),
                ],
            )
            sizes = dict(
                conn.execute(
                    "SELECT request_id,COUNT(payload) FROM request_events GROUP BY request_id"
                )
            )
            self.assertEqual(sizes, {"pending": 0, "reset": 1})

    def test_replan_setting_persists_zero_and_rejects_other_values(self) -> None:
        """Given the dashboard's replan setting, When the user saves zero or invalid values,
        Then the pinned profile keeps zero and invalid edits create no change.

        Source: docs/reference/configuration.md#configuration-files
        """
        activate(self.db)
        self.addCleanup(activate, None)
        self.assertEqual(configuration.request_replan_limit(), 3)
        save_settings({"max_replans": "0"}, lambda value: value)
        self.assertEqual(configuration.request_replan_limit(), 0)
        for invalid in ("", "-1", "4", "1.5", "True"):
            with self.subTest(invalid=invalid), self.assertRaises(InputError):
                save_settings({"max_replans": invalid}, lambda value: value)
        self.assertEqual(configuration.request_replan_limit(), 0)
