"""Exercise journal writes whose awaiting request is cancelled before SQLite replies."""

import asyncio
import tempfile
import threading
import time
import unittest
from collections.abc import Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import patch

from xupon.storage import requests
from xupon.storage.database import Database
from xupon.storage.migration import initialize
from xupon.storage.requests import RequestJournal


class RequestJournalCancellationTests(unittest.IsolatedAsyncioTestCase):
    """Control the write thread to reproduce cancellation during commit."""

    def setUp(self) -> None:
        """Create a journal with a live conversation and no background diagnostics."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Database(Path(folder.name))
        initialize(self.database)
        now = time.time()
        with self.database.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_sessions VALUES ('session',?,?)",
                (now, now + 60),
            )
        self.journal = RequestJournal(self.database)

    def create(self, ident: str) -> Coroutine[Any, Any, None]:
        """Build the awaited admission of a synthetic voice turn."""
        return self.journal.create(
            ident,
            session_id="session",
            owner="fixture",
            original_message="Example request.",
            max_replans=3,
            turn_key=f"session:{ident}",
        )

    async def cancel_write(
        self, operation: Coroutine[Any, Any, Any], owner: object, method: str
    ) -> None:
        """Cancel the task while a known transaction operation is still blocked."""
        original = getattr(owner, method)
        entered, proceed = threading.Event(), threading.Event()

        def block(*args: object, **kwargs: object) -> object:
            """Hold a deterministic cancellation window open on the writer thread."""
            entered.set()
            if not proceed.wait(timeout=5):
                raise TimeoutError("Journal fixture was not released")
            return original(*args, **kwargs)

        with patch.object(owner, method, side_effect=block):
            task = asyncio.create_task(operation)
            entered_in_time = await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            try:
                self.assertTrue(entered_in_time)
                await asyncio.sleep(0)
                self.assertFalse(
                    task.done(), "Journal released its waiter before the write"
                )
            finally:
                proceed.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    def statuses(self) -> list[tuple[object, ...]]:
        """Read persisted lifecycle outcomes for assertions after cancellation returns."""
        with self.database.connect(readonly=True) as conn:
            return [
                tuple(row)
                for row in conn.execute("SELECT id,status FROM requests ORDER BY id")
            ]

    async def test_cancelled_admission_leaves_no_live_request(self) -> None:
        """Given an admission that has started writing, When its caller is cancelled,
        Then the newly committed request is already closed when cancellation returns.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.cancel_write(self.create("request"), requests, "_link_turn")
        self.assertEqual(self.statuses(), [("request", "cancelled")])

    async def test_cancelled_adoption_closes_the_destination(self) -> None:
        """Given a valid follow-up moving into a waiting request,
        When its task is cancelled during the move,
        Then the checkpoints keep the original ID and the request is closed.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("pending")
        await self.journal.record(
            "pending",
            "awaiting_user",
            status="awaiting_user",
            payload={"kind": "clarify"},
        )
        await self.create("incoming")
        await self.journal.record(
            "incoming", "resolved_context", status="contextualizing"
        )
        await self.cancel_write(
            self.journal.adopt("pending", "incoming"), requests, "adopt_pending_turn"
        )
        self.assertEqual(self.statuses(), [("pending", "cancelled")])

    async def test_cancelled_claim_releases_an_undispatched_effect(self) -> None:
        """Given a reservation whose caller is waiting for storage,
        When cancellation prevents the caller from receiving it,
        Then the stored receipt shows that dispatch was never authorized.

        Source: docs/engineering/storage.md#request-journal
        """
        await self.create("request")
        await self.journal.record("request", "executing", status="executing")
        operation = self.journal.claim(
            "request", "fixture-effect", iteration=1, tool="calendar", arguments={}
        )
        await self.cancel_write(operation, self.journal, "_event")
        self.assertEqual(
            await self.journal.effect_outcome("request", "fixture-effect"), "released"
        )
