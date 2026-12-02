"""Verify executor outcomes and code-owned permission metadata at the feature boundary."""

import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import aclosing
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from xupon.conversation.requests.actions import ActionRunner, ApprovedAction
from xupon.conversation.requests.checkpoints import Checkpoints
from xupon.conversation.requests.contracts import Input, RequestContext
from xupon.conversation.requests.execution import (
    ToolOutcome,
    available_tools,
    execute_tool,
    prepare_tool,
    tool_metadata,
)
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import RoutingError
from xupon.conversation.routing.state import Lease
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.calendar.events import CalendarError, validate_arguments
from xupon.features.calendar.sqlite_store import CalendarStore
from xupon.features.people.workflow import NOTIFICATION_FUNCTION
from xupon.features.research.errors import ResearchError, ResearchNoEvidence


class ToolExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_exposes_observed_evidence_without_writing_a_reply(self):
        """Given a public lookup and a synthetic search provider,
        When the validated query executes,
        Then progress and typed evidence have separate outputs and only the query leaves the worker.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        evidence = {
            "text": "The museum opens at 10.",
            "sources": [{"title": "Museum", "url": "https://example.org/museum"}],
        }
        research = AsyncMock()
        research.search.return_value = evidence
        services = ToolServices(research=research)
        prepared = prepare_tool(
            ToolCall("consultar_web", {"consulta": "Museum opening hours"}),
            available_tools(services, False),
            original="When does it open?",
            resolved="When does the museum open?",
        )

        parts = [
            part
            async for part in execute_tool(
                services, prepared, conversation_id="session"
            )
        ]

        self.assertEqual(
            [part["phase"] for part in parts if isinstance(part, dict)],
            ["searching", "done"],
        )
        self.assertEqual(parts[-1], ToolOutcome("success", evidence))
        research.search.assert_awaited_once_with(
            "Museum opening hours", conversation_id="session"
        )

    async def test_empty_and_transport_failure_are_different_outcomes(self):
        """Given an empty lookup and a lookup that timed out,
        When the shared executor completes each call,
        Then only the failed transport is eligible for a technical retry.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        research = AsyncMock()
        services = ToolServices(research=research)
        prepared = prepare_tool(
            ToolCall("consultar_web", {"consulta": "Museum opening hours"}),
            available_tools(services, False),
            original="Find the museum hours.",
        )

        async def timeout(*args, **kwargs):
            """Simulate an existing adapter error with its transport cause retained."""
            raise ResearchError("Search timed out.") from TimeoutError()

        research.search.return_value = {"text": "", "sources": []}
        empty = [part async for part in execute_tool(services, prepared)][-1]
        research.search.side_effect = timeout
        failed = [part async for part in execute_tool(services, prepared)][-1]
        research.search.side_effect = ResearchNoEvidence("Search returned no sources.")
        no_sources = [part async for part in execute_tool(services, prepared)][-1]

        self.assertIsInstance(empty, ToolOutcome)
        self.assertEqual((empty.status, empty.retryable), ("empty", False))
        self.assertIsInstance(failed, ToolOutcome)
        self.assertEqual((failed.status, failed.retryable), ("failed", True))
        self.assertEqual(no_sources, ToolOutcome("empty", error_code="empty_search"))

    async def test_superseded_search_does_not_dispatch(self):
        """Given a search that has only published its progress,
        When a newer voice turn supersedes it,
        Then the pending call never reaches the provider.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        research = AsyncMock()
        services = ToolServices(research=research)
        prepared = prepare_tool(
            ToolCall("consultar_web", {"consulta": "Museum opening hours"}),
            available_tools(services, False),
            original="Find the museum hours.",
        )
        active = True
        async with aclosing(
            execute_tool(services, prepared, active=lambda: active)
        ) as stream:
            self.assertEqual((await anext(stream))["phase"], "searching")
            active = False
            with self.assertRaises(asyncio.CancelledError):
                await anext(stream)
        research.search.assert_not_awaited()

    async def test_notification_result_keeps_private_topic_in_the_local_panel(self):
        """Given an authorized notification settings panel with a private topic,
        When its tool result is projected for the request,
        Then the local panel retains the topic and the typed outcome contains only status.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        people = Mock()
        people.settings_snapshot.return_value = {
            "people": [
                {
                    "topic": "private-topic",
                    "status": "confirmed",
                    "test_status": "scheduled",
                }
            ],
        }
        people.notification = AsyncMock(return_value="Notification settings opened.")
        services = ToolServices()
        prepared = prepare_tool(
            ToolCall(NOTIFICATION_FUNCTION, {"acao": "mostrar_configuracao"}),
            available_tools(services, True),
            original="Show my notification settings.",
        )

        parts = [part async for part in execute_tool(services, prepared, people=people)]

        self.assertIn("private-topic", repr(parts[:-1]))
        self.assertEqual(
            parts[-1],
            ToolOutcome(
                "success",
                {
                    "subscriptions": [
                        {"status": "confirmed", "test_status": "scheduled"}
                    ]
                },
                "Notification settings opened.",
            ),
        )

    async def test_superseded_calendar_reservation_is_released_before_dispatch(self):
        """Given a calendar mutation whose durable reservation is in flight,
        When the active voice turn is superseded before the reservation returns,
        Then the reservation is released and the calendar receives no call.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        lease = Lease("session", "old-turn")
        request = RequestContext("request", [Input("create", "create")], 0)
        journal = Mock()
        journal.finish_effect = AsyncMock()

        async def reserve(*args, **kwargs):
            """Simulate a newer voice turn winning while SQLite was writing."""
            lease.active = False
            return True

        journal.claim = AsyncMock(side_effect=reserve)
        calendar = AsyncMock()
        services = ToolServices(calendar=calendar)
        prepared = prepare_tool(
            ToolCall(
                "calendario", {"acao": "criar", "data": "2026-09-21", "titulo": "Visit"}
            ),
            available_tools(services, True),
            original="Create a visit.",
        )
        runner = ActionRunner(
            Checkpoints(journal, request), lease, services, None, {}, Mock()
        )
        async with aclosing(
            runner.run(ApprovedAction(prepared, "Create a visit."))
        ) as stream:
            with self.assertRaises(asyncio.CancelledError):
                await anext(stream)
        journal.finish_effect.assert_awaited_once_with(
            "request",
            prepared.operation_key,
            outcome="released",
        )
        calendar.execute.assert_not_awaited()

    async def test_calendar_effect_is_code_owned_and_requires_an_author(self):
        """Given a calendar creation with a normalized title and no authorized author,
        When the code prepares and then attempts to dispatch it,
        Then it has a stable operation key and the calendar is never called.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        calendar = AsyncMock()
        services = ToolServices(calendar=calendar)
        specs = available_tools(services, False)
        first = prepare_tool(
            ToolCall(
                "calendario",
                {"acao": "criar", "data": "2026-09-21", "titulo": "  Museum visit "},
            ),
            specs,
            original="Add Museum visit to the calendar.",
        )
        duplicate = prepare_tool(
            ToolCall(
                "calendario",
                {
                    "acao": "criar",
                    "data": "2026-09-21",
                    "titulo": "Museum visit",
                    "hora": "",
                },
            ),
            specs,
            original="Add Museum visit to the calendar.",
        )
        self.assertEqual(first.operation_key, duplicate.operation_key)
        self.assertEqual(first.effect, "mutation")
        self.assertFalse(first.confirmation_required)
        self.assertFalse(tool_metadata(specs[0])["confirmation_required"])

        for args in (
            {"acao": "remover", "data": "2026-09-21", "id": "event-id"},
            {"acao": "remover_todos", "data": "2026-09-21", "escopo": "dia"},
        ):
            removal = prepare_tool(
                ToolCall("calendario", args), specs, original="Remove my events."
            )
            self.assertEqual(removal.effect, "destructive")
            self.assertFalse(removal.confirmation_required)
        for scope, days in (
            ("mes", ("2026-09-21", "2026-09-01")),
            ("agenda", ("2026-09-21", "2026-10-01")),
        ):
            keys = {
                prepare_tool(
                    ToolCall(
                        "calendario",
                        {"acao": "remover_todos", "data": day, "escopo": scope},
                    ),
                    specs,
                    original="Remove all my events in this scope.",
                ).operation_key
                for day in days
            }
            self.assertEqual(len(keys), 1)
        blocked = [part async for part in execute_tool(services, first)][-1]
        self.assertIsInstance(blocked, ToolOutcome)
        self.assertEqual(
            (blocked.status, blocked.error_code), ("failed", "not_authorized")
        )
        calendar.execute.assert_not_awaited()

    def test_missing_tool_is_rejected_before_argument_normalization(self):
        """Given an unavailable calendar capability,
        When the selected call still references it,
        Then argument validation rejects the proposal before dispatch.

        Source: docs/engineering/intent-routing.md#add-a-capability
        """
        with self.assertRaises(RoutingError):
            prepare_tool(
                ToolCall("calendario", {"acao": "consultar", "data": "2026-09-21"}),
                tools_for("research.web"),
                original="Read my calendar.",
            )

    def test_failed_calendar_receipt_transaction_rolls_back_event(self):
        """Given a durable receipt that cannot be written during an event transaction,
        When the calendar stages its event and receipt,
        Then neither update survives the rollback.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        with tempfile.TemporaryDirectory() as folder:
            store = CalendarStore(Path(folder) / "calendar.sqlite3")
            args = validate_arguments(
                {"acao": "criar", "data": "2026-09-21", "titulo": "Museum visit"}
            )
            author = {"id": "maya", "name": "Maya"}
            with store.connect() as conn:
                conn.execute("CREATE TABLE receipts (event_id TEXT PRIMARY KEY)")
                conn.commit()

            def write_receipt(conn, result):
                """Write into the same transaction, then simulate a failed durable claim."""
                conn.execute("INSERT INTO receipts VALUES (?)", (result["event_id"],))
                raise sqlite3.IntegrityError("Missing dispatch claim")

            with self.assertRaises(CalendarError):
                store.apply_and_read(args, author, on_commit=write_receipt)

            with store.connect() as conn:
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0
                )
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0], 0
                )
