"""Exercise admission and dispatch across long-lived voice sessions."""

import json
import tempfile
import unittest
from asyncio import CancelledError
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.support.route_coordinator import RouteCoordinatorFixture
from tests.support.router import LIGHT
from xupon.conversation.identifiers import issue_id
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.routing.coordinator import spoken
from xupon.conversation.routing.state import RoutingState
from xupon.conversation.tools import ToolCall


class ReplayWindowTests(unittest.TestCase):
    """Use the same turn tokens as the streaming and batch workers."""

    def test_resumed_uuid_snapshot_issues_ordered_turns(self) -> None:
        """Given an unexpired household snapshot written with random UUIDs,
        When a new worker resumes it and receives two new turns out of order,
        Then it preserves the old session and history while rejecting the late new turn.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        session = "ed71429abac941cdaf28c53bed1693f1"
        old_token = f"{session}:4ed802a72d754832ae16ede647d08098"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "memory.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "session_id": session,
                        "started_at": 1,
                        "expires_at": 100,
                        "records": [
                            {"id": old_token, "question": "previous", "answer": "reply"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with closing(ConversationMemory(path, clock=lambda: 2.0)) as memory:
                first, history = memory.begin("first")
                second, _ = memory.begin("second")
                self.assertEqual(memory.session_id, session)
                self.assertEqual(
                    [item["text"] for item in history], ["previous", "reply"]
                )
                state = RoutingState(2)
                self.assertTrue(state.begin(session, second)[1])
                self.assertFalse(state.begin(session, first)[1])

    def test_invalid_or_superseded_turn_cannot_close_the_live_session(self) -> None:
        """Given an active turn and a request with the wrong owning session or a revoked lease,
        When the invalid request tries to start a session or rotate ownership,
        Then the live session still accepts legitimate new commands.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        state = RoutingState(2)
        session = issue_id()
        old, _ = state.begin(session, issue_id())
        current, _ = state.begin(session, issue_id())
        self.assertFalse(state.begin("unrelated", f"{session}:{issue_id()}")[1])
        with self.assertRaises(CancelledError):
            state.rotate(old)
        self.assertTrue(state.dispatch(current, 0))
        # A numeric-looking opaque ID cannot move the native sequence watermark.
        self.assertTrue(state.begin(session, "f" * 32)[1])
        self.assertTrue(state.begin(session, issue_id())[1])

    def test_delayed_voice_turn_cannot_supersede_a_newer_turn(self) -> None:
        """Given two voice turns created in order but delivered in reverse,
        When the older request reaches routing for the first time,
        Then it cannot dispatch or take ownership from the current turn.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        memory = ConversationMemory()
        first, _ = memory.begin("first")
        second, _ = memory.begin("second")
        state = RoutingState(2)
        current, _ = state.begin(memory.session_id, second)
        late, fresh = state.begin(memory.session_id, first)
        self.assertFalse(fresh)
        self.assertFalse(state.dispatch(late, 0))
        self.assertTrue(state.dispatch(current, 0))

    def test_long_session_releases_old_receipts_and_rejects_first_turn(self) -> None:
        """Given a long session whose first action has already reached a device,
        When more than a thousand turns arrive followed by that original ID,
        Then only a bounded set of receipts remains and the action cannot run twice.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        state = RoutingState(2)
        memory = ConversationMemory()
        first, _ = memory.begin("first")
        lease, fresh = state.begin(memory.session_id, first)
        self.assertTrue(fresh and state.dispatch(lease, 0))
        for _ in range(1024):
            turn, _ = memory.begin("next")
            self.assertTrue(state.begin(memory.session_id, turn)[1])
        self.assertLessEqual(len(state.seen), 32)
        replay, fresh = state.begin(memory.session_id, first)
        self.assertFalse(fresh)
        self.assertFalse(state.dispatch(replay, 0))

    def test_old_native_sessions_cannot_return_or_allocate_a_replay_database(
        self,
    ) -> None:
        """Given thousands of distinct sessions minted by this worker,
        When an ended session or a delayed older session arrives,
        Then it cannot displace the current turn and exact replay protection needs no disk.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        state = RoutingState(2)
        delayed, first = issue_id(), issue_id()
        with patch(
            "xupon.conversation.routing.replay.sqlite3.connect",
            side_effect=AssertionError,
        ):
            state.begin(first, issue_id())
            for _ in range(2048):
                session = issue_id()
                current, fresh = state.begin(session, f"{session}:{issue_id()}")
                self.assertTrue(fresh)
            for stale in (first, delayed):
                old, fresh = state.begin(stale, issue_id())
                self.assertFalse(fresh)
                self.assertFalse(state.dispatch(old, 0))
            self.assertTrue(state.dispatch(current, 0))

    def test_opaque_ids_remain_exact_across_eviction_and_concurrent_retries(
        self,
    ) -> None:
        """Given external identifiers with no creation order that have overflowed the in-memory window,
        When concurrent retries, fresh IDs and an old session arrive,
        Then fresh IDs still work, only one caller claims each turn and old IDs cannot dispatch.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        state = RoutingState(2)
        self.addCleanup(state.close)
        for index in range(100):
            self.assertTrue(state.begin(f"session-{index}", "first")[1])
        for index in reversed(range(100)):
            self.assertTrue(state.begin("session-99", index)[1])
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(
                pool.map(lambda _: state.begin("session-99", "parallel")[1], range(16))
            )
        self.assertEqual(claims.count(True), 1)
        for session, turn in (("session-99", 99), ("session-0", "another")):
            old, fresh = state.begin(session, turn)
            self.assertFalse(fresh)
            self.assertFalse(state.dispatch(old, 0))
        state.close()
        self.assertFalse(state.begin("another-session", "new")[1])

    def test_rotation_protects_rekeyed_turn_after_receipt_eviction(self) -> None:
        """Given a reset command rekeyed into a new session while the same turn continues,
        When both original and rekeyed tokens are retried after eviction,
        Then neither token can reclaim the action.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        state = RoutingState(2)
        memory = ConversationMemory()
        original, _ = memory.begin("change the subject")
        old_session = memory.session_id
        lease, _ = state.begin(old_session, original)
        self.assertTrue(state.dispatch(lease, 0))
        new_session = state.rotate(lease)
        rekeyed = memory.restart_turn(original, new_session)
        self.assertIsNotNone(rekeyed)
        for _ in range(100):
            token, _ = memory.begin("next")
            self.assertTrue(state.begin(new_session, token)[1])
        for session, retry in (
            (old_session, original),
            (new_session, rekeyed),
            (new_session, original),
        ):
            old, fresh = state.begin(session, retry)
            self.assertFalse(fresh)
            self.assertFalse(state.dispatch(old, 0))


class ReplayDispatchTests(RouteCoordinatorFixture):
    """Verify admission before model selection and device execution on the normal routed path."""

    async def test_stale_voice_command_never_reaches_the_model_or_device_again(
        self,
    ) -> None:
        """Given a successful device command whose detailed receipt has since expired,
        When the same voice token is delivered again,
        Then the router reports it as stale and the model and device are each invoked only once.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        session = issue_id()
        token = f"{session}:{issue_id()}"
        self.choose("turn on the light", LIGHT, ToolCall("light", {"room": "kitchen"}))
        await self.run_turn("turn on the light", token, session=session)
        for _ in range(100):
            self.app.state.begin(session, f"{session}:{issue_id()}")
        reply = await self.run_turn("turn on the light", token, session=session)
        self.assertEqual(reply, [spoken("stale_turn")])
        self.assertEqual(len(self.router.inputs), 1)
        self.assertEqual(self.effects, [("light", {"room": "kitchen"})])
