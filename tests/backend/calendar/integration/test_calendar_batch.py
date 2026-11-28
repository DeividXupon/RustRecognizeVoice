"""Behavior tests for calendar batch."""

from tests.support.people import populate
import asyncio
from pathlib import Path
import sqlite3
import tempfile
import unittest
import httpx
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import (
    CalendarError,
    CalendarService,
    CalendarStore,
    spoken_result,
    validate_arguments,
)
from tests.support.tool_stream import connection, event
from xupon.features.people.profiles import PeopleStore
from xupon.bootstrap.reminders import people_workflow


class CalendarBatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "calendar.sqlite3"
        self.author = {"id": "deivid", "name": "Deivid"}
        self.speaker = {"phase": "known", "speaker_id": "Deivid-Souza"}
        store = populate(PeopleStore(Path(self.folder.name) / "people"))
        store.update_notifications("deivid", lambda s: s.update(status="confirmed"))
        self.people = people_workflow(store)
        self.service = CalendarService(
            CalendarStore(self.path),
            BrasilAPI(
                httpx.MockTransport(
                    lambda r: httpx.Response(
                        200, json=[{"date": "2026-12-25", "name": "Natal"}]
                    )
                )
            ),
        )
        self.items = [
            dict(data="2026-12-25", titulo="Almoço", hora="12:30"),
            dict(data="2026-12-26", titulo="Viagem"),
            dict(data="2027-01-03", titulo="Retorno", hora="09:00"),
        ]

    async def create(self):
        return await self.service.execute(
            dict(acao="criar_lote", eventos=self.items), author=self.author
        )

    async def test_batch_creation_spans_months_and_repetition_never_duplicates(
        self,
    ) -> None:
        """Given a disposable household agenda,
        When a multi-month batch is submitted twice,
        Then events appear in their months exactly once.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L36-L47
        """
        result = await self.create()
        self.assertEqual(result["created_count"], 3)
        self.assertEqual(result["selected_date"], "2026-12-25")
        self.assertEqual(len(result["events"]), 2)
        self.assertIn("Anotei 3 novos eventos", spoken_result(result))
        first_ids = [r["id"] for r in self.service.store.routing_snapshot()["events"]]
        result = await self.create()
        self.assertEqual(result["created_count"], 0)
        self.assertEqual(result["existing_count"], 3)
        self.assertIn("3 eventos já estavam cadastrados", spoken_result(result))
        self.assertEqual(
            first_ids,
            [r["id"] for r in CalendarStore(self.path).routing_snapshot()["events"]],
        )

    async def test_invalid_item_rejects_entire_batch_before_storage(self) -> None:
        """Given a disposable household agenda,
        When one item in a batch is invalid,
        Then no item reaches storage.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L49-L57
        """
        for invalid in (
            dict(data="2026-02-30", titulo="Erro"),
            dict(data="2026-12-25", titulo="Erro", hora="25:00"),
            dict(data="2026-12-25"),
            dict(acao="remover_todos", data="2026-12-25", titulo="Erro"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(CalendarError):
                await self.service.execute(
                    dict(acao="criar_lote", eventos=[self.items[0], invalid]),
                    author=self.author,
                )
            self.assertFalse(self.path.exists())
        for items in ([], self.items * 17):
            with self.assertRaises(CalendarError):
                validate_arguments(dict(acao="criar_lote", eventos=items))

    async def test_sql_failure_rolls_back_already_inserted_batch_items(self) -> None:
        """Given a disposable household agenda,
        When SQLite fails after the first insertion,
        Then the transaction rolls back the whole batch.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L59-L65
        """
        await self.service.execute(
            dict(acao="consultar", data="2026-12-25"), author=self.author
        )
        with sqlite3.connect(self.path) as conn:
            conn.execute(
                "CREATE TRIGGER fail_test BEFORE INSERT ON events WHEN NEW.title='Viagem' BEGIN SELECT RAISE(ABORT, 'test failure'); END"
            )
        with self.assertRaises(CalendarError):
            await self.create()
        self.assertEqual(self.service.store.routing_snapshot()["total"], 0)

    async def test_remove_all_removes_every_month_but_preserves_holidays(self) -> None:
        """Given a disposable household agenda,
        When the owner removes their entire agenda,
        Then personal entries across months disappear and holidays remain.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L67-L77
        """
        await self.create()
        result = await self.service.execute(
            dict(acao="remover_todos", escopo="agenda", data="2026-12-25"),
            author=self.author,
        )
        self.assertEqual(result["removed_count"], 3)
        self.assertEqual(result["events"], [])
        self.assertEqual(self.service.store.routing_snapshot()["total"], 0)
        self.assertEqual(result["holidays"], [{"date": "2026-12-25", "name": "Natal"}])
        self.assertIn("3 eventos pessoais da agenda inteira", spoken_result(result))
        again = await self.service.execute(
            dict(acao="remover_todos", escopo="agenda"), author=self.author
        )
        self.assertEqual(again["status"], "empty_scope")
        self.assertNotIn("Removi", spoken_result(again))

    async def test_day_and_month_removal_never_expands_scope(self) -> None:
        """Given a disposable household agenda,
        When a day or month is selected for bulk removal,
        Then events outside the requested scope survive.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L79-L92
        """
        await self.create()
        day = await self.service.execute(
            dict(acao="remover_todos", escopo="dia", data="2026-12-25"),
            author=self.author,
        )
        self.assertEqual(day["removed_count"], 1)
        self.assertEqual([r["date"] for r in day["events"]], ["2026-12-26"])
        month = await self.service.execute(
            dict(acao="remover_todos", escopo="mes", data="2026-12-01"),
            author=self.author,
        )
        self.assertEqual(month["removed_count"], 1)
        self.assertEqual(month["events"], [])
        self.assertEqual(
            self.service.store.routing_snapshot()["events"][0]["date"], "2027-01-03"
        )
        for args in (
            dict(acao="remover_todos"),
            dict(acao="remover_todos", escopo="dia"),
            dict(acao="remover_todos", escopo="agenda", titulo="Almoço"),
        ):
            with self.assertRaises(CalendarError):
                await self.service.execute(args, author=self.author)
        self.assertEqual(self.service.store.routing_snapshot()["total"], 1)

    async def test_spoken_queries_distinguish_one_day_from_the_month(self) -> None:
        """Given a disposable household agenda,
        When the speaker asks about a day or a month,
        Then the spoken result uses the requested date range.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L94-L102
        """
        await self.create()
        day = await self.service.execute(
            dict(acao="consultar", data="2026-12-25"), author=self.author
        )
        self.assertIn("Almoço", spoken_result(day))
        self.assertNotIn("Viagem", spoken_result(day))
        month = await self.service.execute(
            dict(acao="consultar", data="2026-12-01", escopo="mes"), author=self.author
        )
        self.assertIn("Almoço", spoken_result(month))
        self.assertIn("Viagem", spoken_result(month))
        self.assertNotIn("Retorno", spoken_result(month))

    async def test_routing_snapshot_refreshes_after_removal_and_is_explicit_when_unavailable(
        self,
    ) -> None:
        """Given a disposable household agenda,
        When entries are removed or storage becomes unavailable,
        Then the router inventory reflects the change or reports unavailability.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L104-L114
        """
        self.assertEqual(self.service.store.routing_snapshot()["total"], 0)
        self.assertFalse(self.path.exists())
        await self.create()
        snapshot = self.service.store.routing_snapshot(limit=1)
        self.assertTrue(snapshot["truncated"])
        self.assertEqual(snapshot["total"], 3)
        await self.service.execute(
            dict(acao="remover_todos", escopo="agenda"), author=self.author
        )
        self.assertEqual(self.service.store.routing_snapshot()["events"], [])
        self.path.write_bytes(b"corrupt database")
        self.assertEqual(self.service.store.routing_snapshot(), {"unavailable": True})

    async def test_cancelled_batch_cannot_write_later(self) -> None:
        """Given a disposable household agenda,
        When a batch operation is cancelled before writing,
        Then no delayed write creates any event.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L116-L127
        """
        entered = asyncio.Event()

        async def wait(year):
            entered.set()
            await asyncio.Event().wait()

        self.service.holidays = wait
        task = asyncio.create_task(self.create())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.path.exists())

    async def test_two_batch_turns_refresh_screen_data_and_share_persisted_confirmation(
        self,
    ) -> None:
        """Given a disposable household agenda,
        When two batch turns update the agenda,
        Then the screen and spoken confirmation agree with committed records.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_batch.py#L129-L144
        """
        for args, expected in [
            (dict(acao="criar_lote", eventos=self.items), 3),
            (dict(acao="remover_todos", escopo="agenda", data="2026-12-25"), 0),
        ]:
            call = {"functionCall": {"name": "calendario", "args": args}}
            async with connection([event([call])], None) as (api, requests, _):
                api.calendar = self.service
                api.people = self.people
                output = [
                    x async for x in api.stream("Pedido de lote", speaker=self.speaker)
                ]
            self.assertEqual(len(requests), 1)
            self.assertIn("Inventário atual", str(requests[0]["systemInstruction"]))
            panel = output[1]
            self.assertEqual(panel["event"], "calendar")
            self.assertEqual(panel["phase"], "done")
            self.assertEqual(len(panel["data"]["events"]), min(expected, 2))
            self.assertEqual(output[-1], spoken_result(panel["data"]))
            self.assertEqual(self.service.store.routing_snapshot()["total"], expected)
