"""Exercise session recaps, scope recovery and archive retention in SQLite."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from xupon.conversation.memory import ConversationMemory
from xupon.conversation.routing.contracts import TopicNote
from xupon.conversation.routing.state import RoutingState
from xupon.features.dashboard import household
from xupon.storage import telemetry
from xupon.storage.database import Database
from xupon.storage.lifecycle import begin_run, collect_expired
from xupon.storage.migration import initialize
from xupon.storage.session_history import save_topics


class SessionHistoryTests(unittest.TestCase):
    """Use a separate installation for every session lifetime scenario."""

    def setUp(self) -> None:
        """Create a disposable home for the worker database and dashboard views."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Database(Path(directory.name))

    def test_session_summary_restores_active_scopes_and_survives_natural_expiration(
        self,
    ) -> None:
        """Given a conversation with public and speaker-scoped topic notes,
        When a fresh router opens it and its context later expires,
        Then the router restores its eligible notes and the panel keeps the recap without the transcript.

        Source: docs/engineering/storage.md#conversation-and-diagnostics
        """
        initialize(self.db)
        begin_run(self.db, "run", "run", "fixture", "streaming")
        runtime = telemetry.Runtime(self.db, "run")
        telemetry.activate(runtime)
        self.addCleanup(telemetry.activate, None)
        self.addCleanup(runtime.close)
        now = [time.time()]
        memory = ConversationMemory(
            database=self.db, clock=lambda: now[0], initial_seconds=60
        )
        self.addCleanup(memory.close)
        token, _ = memory.begin("Full fixture question")
        session = memory.session_id
        routing = RoutingState(4)
        lease, _ = routing.begin(session, token)
        routing.record(
            lease,
            "",
            {"path": "research.web"},
            topic=TopicNote("LEGO Marvel", "Playable heroes"),
        )
        routing.record(
            lease,
            "fixture-speaker-id",
            {"path": "conversation.answer"},
            topic=TopicNote("Puzzle games", "Recommendations"),
        )
        routing.record(
            lease,
            None,
            {"path": "conversation.answer"},
            topic=TopicNote("Zelda", "Graphics"),
        )
        memory.close()
        runtime.close()

        reopened = ConversationMemory(database=self.db, clock=lambda: now[0])
        self.addCleanup(reopened.close)
        restored = RoutingState(4)
        new_lease, _ = restored.begin(session, 2)
        self.assertEqual(
            restored.session_summary(new_lease, ""),
            "- Zelda: Graphics\n- LEGO Marvel: Playable heroes",
        )
        self.assertIn(
            "Puzzle games", restored.session_summary(new_lease, "fixture-speaker-id")
        )
        self.assertNotIn(
            "Zelda", restored.session_summary(new_lease, "fixture-speaker-id")
        )

        now[0] += 61
        self.assertTrue(reopened.expire())
        reopened.close()
        history = household.sessions(self.db, {})
        self.assertEqual(
            history["items"],
            [
                {
                    "id": session,
                    "started_at": now[0] - 61,
                    "expires_at": now[0] - 1,
                    "ended_at": now[0] - 1,
                    "turn_count": 1,
                    "active": False,
                    "summary": "- Zelda: Graphics\n- Puzzle games: Recommendations\n- LEGO Marvel: Playable heroes",
                }
            ],
        )
        self.assertNotIn("Full fixture question", json.dumps(history))
        self.assertNotIn("fixture-speaker-id", json.dumps(history))
        self.assertEqual(household.conversation(self.db, {})["items"], [])
        with patch(
            "xupon.storage.lifecycle.time.time", return_value=now[0] + 30 * 86400
        ):
            collect_expired(self.db)
        self.assertEqual(household.sessions(self.db, {})["items"], [])

    def test_upgrade_lists_previous_session_after_starting_another(self) -> None:
        """Given a version-one database containing a still-active conversation,
        When it is upgraded and the user explicitly discards that context,
        Then the dashboard still lists the previous session as ended.

        Source: docs/engineering/storage.md#conversation-and-diagnostics
        """
        initialize(self.db)
        memory = ConversationMemory(database=self.db)
        memory.begin("Legacy fixture question")
        memory.close()
        session = memory.session_id
        with self.db.transaction() as conn:
            conn.execute("DROP TRIGGER discard_request_content")
            for table in ("request_events", "request_turns", "requests"):
                conn.execute(f"DROP TABLE {table}")
            conn.execute("DROP TABLE session_history")
            conn.execute("DROP TABLE routing_trace")
            conn.execute("ALTER TABLE provider_calls DROP COLUMN diagnostics")
            conn.execute("PRAGMA user_version = 1")
        initialize(self.db)
        initialize(self.db)
        items = household.sessions(self.db, {})["items"]
        assert isinstance(items, list)
        self.assertEqual(len(items), 1)
        self.assertEqual(
            (
                items[0]["id"],
                items[0]["active"],
                items[0]["turn_count"],
                items[0]["summary"],
            ),
            (session, True, 1, ""),
        )
        with self.db.transaction() as conn:
            save_topics(conn, session, "- Zelda", (("Zelda", None, ""),))
        reopened = ConversationMemory(database=self.db)
        reopened.reset()
        reopened.begin("New fixture conversation")
        reopened.close()
        archived = household.sessions(self.db, {})["items"]
        assert isinstance(archived, list)
        self.assertEqual(len(archived), 2)
        self.assertTrue(archived[0]["active"])
        self.assertEqual(archived[1]["id"], session)
        self.assertFalse(archived[1]["active"])
        self.assertEqual(archived[1]["summary"], "- Zelda")
        self.assertLess(archived[1]["ended_at"], archived[1]["expires_at"])
        self.assertEqual(
            household.conversation(self.db, {})["items"][0]["question"],
            "New fixture conversation",
        )
