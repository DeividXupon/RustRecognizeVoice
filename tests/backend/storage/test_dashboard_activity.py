"""Exercise dashboard filters against a synthetic installation database."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from tests.support.route_coordinator import RouteCoordinatorFixture
from tests.support.router import LIGHT
from xupon.conversation.routing.contracts import Clarification, RouteStep, RoutingError
from xupon.conversation.routing.recovery import TranscriptRecovery
from xupon.conversation.tools import ToolCall
from xupon.features.dashboard.activity import activity, turn_details
from xupon.storage import telemetry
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


class DashboardRoutingTests(RouteCoordinatorFixture):
    """Read routing decisions through the per-turn dashboard projection."""

    async def test_turn_details_show_the_route_taken(self) -> None:
        """Given a compound request resolved with context, a missing argument and two repair attempts,
        When the router handles the turns and the dashboard requests the recorded steps,
        Then each turn exposes its ordered decisions and actions without transcripts or tool arguments.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory))
            initialize(db)
            begin_run(db, "demo", "demo", "fixture", "streaming")
            runtime = telemetry.Runtime(db, "demo")
            telemetry.activate(runtime)
            try:
                self.choose("Set the scene", "conversation.answer")
                await self.run_turn("Set the scene", 1)
                telemetry.record_metrics(1, "done", {}, None)

                request = "Turn it on and tell me a story"
                self.router.decisions.extend(
                    [
                        [("needs_context", request)],
                        [
                            (LIGHT, "Turn it on"),
                            ("conversation.answer", "tell me a story"),
                        ],
                    ]
                )
                self.router.calls.append(
                    ToolCall("light", {"room": "private fixture room"})
                )
                with telemetry.in_turn(2):
                    await self.run_turn(request, 2)

                self.choose(
                    "Turn off a light", LIGHT, Clarification("Which room?", "light")
                )
                with telemetry.in_turn(3):
                    await self.run_turn("Turn off a light", 3)

                corrected = "Tell me about Lisbon"
                self.router.recover_transcript = AsyncMock(
                    side_effect=[
                        TranscriptRecovery(
                            corrected, (RouteStep("conversation.answer", corrected),)
                        ),
                        None,
                    ]
                )
                for turn in (4, 5):
                    self.router.decisions.append(RoutingError("Unresolved fixture"))
                    with telemetry.in_turn(turn):
                        await self.run_turn("Tell me about Lis bon", turn)
            finally:
                telemetry.activate(None)
                runtime.close()

            expected = {
                1: [],
                2: [
                    ("decision", ["needs_context"], None),
                    ("context_retry", [], None),
                    ("decision", [LIGHT, "conversation.answer"], None),
                    ("validation", [LIGHT], "light"),
                    ("dispatch", [LIGHT], "light"),
                    ("dispatch", ["conversation.answer"], None),
                ],
                3: [("decision", [LIGHT], None), ("clarification", [LIGHT], "light")],
                4: [
                    ("rejected", [], None),
                    ("recovery_started", [], None),
                    ("recovery_accepted", ["conversation.answer"], None),
                    ("dispatch", ["conversation.answer"], None),
                ],
                5: [
                    ("rejected", [], None),
                    ("recovery_started", [], None),
                    ("fallback", ["conversation.answer"], None),
                    ("dispatch", ["conversation.answer"], None),
                ],
            }
            for turn, stages in expected.items():
                with self.subTest(turn=turn):
                    details = turn_details(db, f"demo:{turn}")
                    assert details is not None
                    events = details["routing_trace"]
                    assert isinstance(events, list)
                    self.assertEqual(
                        [(row["stage"], row["routes"], row["tool"]) for row in events],
                        stages,
                    )
                    for private in (
                        request,
                        corrected,
                        "private fixture room",
                        "Which room?",
                    ):
                        self.assertNotIn(private, str(events))
