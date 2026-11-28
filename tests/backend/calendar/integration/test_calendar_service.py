"""Behavior tests for calendar service."""

import asyncio
from pathlib import Path
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
from xupon.conversation.ports import AnswerError
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import (
    CalendarService,
    CalendarStore,
    CalendarError,
    CalendarBrowser,
    validate_arguments,
)
from tests.support.tool_stream import connection, event, backend

HOLIDAYS = [
    {"date": "2026-12-25", "name": "Natal"},
    {"date": "2026-11-20", "name": "Dia da consciência negra"},
]


class CalendarServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "calendar" / "calendar.sqlite3"
        self.requests = []

        async def handle(request):
            self.requests.append(request)
            return httpx.Response(200, json=HOLIDAYS)

        self.transport = httpx.MockTransport(handle)
        self.service = CalendarService(
            CalendarStore(self.path), BrasilAPI(self.transport)
        )

    async def test_event_and_holiday_coexist_and_survive_restart(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When a holiday and a personal entry share a date,
        Then both survive reopening the calendar.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L31-L47
        """
        args = dict(
            acao="criar",
            data="2026-12-25",
            titulo="Almoço em família",
            hora="12:30",
            descricao="Levar sobremesa",
        )
        result = await self.service.execute(args)
        self.assertTrue(result["created"])
        self.assertEqual(result["holidays"], [HOLIDAYS[0]])
        event_id = result["event_id"]
        self.assertEqual(result["events"][0]["time"], "12:30")
        self.assertEqual(result["events"][0]["timezone"], "America/Sao_Paulo")
        self.assertFalse(result["notifications_enabled"])
        another = CalendarService(CalendarStore(self.path), BrasilAPI(self.transport))
        read = await another.execute(dict(acao="consultar", data="2026-12-25"))
        self.assertEqual(read["events"][0]["id"], event_id)
        self.assertEqual(read["events"][0]["description"], "Levar sobremesa")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(
            str(self.requests[0].url), "https://brasilapi.com.br/api/feriados/v1/2026"
        )
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)

    async def test_duplicate_request_preserves_id_and_time_omitted_is_all_day(
        self,
    ) -> None:
        """Given a calendar backed by temporary SQLite,
        When a creation without a time is repeated,
        Then the same all-day event ID is returned.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L49-L57
        """
        args = dict(acao="criar", data="2026-12-25", titulo="Comprar pão")
        first = await self.service.execute(args)
        second = await self.service.execute(args)
        self.assertEqual(first["event_id"], second["event_id"])
        self.assertFalse(second["created"])
        self.assertEqual(second["status"], "existing")
        self.assertEqual(len(second["events"]), 1)
        self.assertEqual(second["events"][0]["time"], "")

    async def test_multiple_same_day_notes_sorted_and_month_isolation(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When several notes exist across dates and months,
        Then the selected month contains ordered entries.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L59-L64
        """
        for day, title, hour in [
            ("2026-12-25", "Jantar", "20:00"),
            ("2026-12-25", "Anotação", ""),
            ("2026-12-25", "Almoço", "12:30"),
            ("2026-11-25", "Outra", ""),
        ]:
            await self.service.execute(
                dict(acao="criar", data=day, titulo=title, hora=hour)
            )
        result = await self.service.execute(dict(acao="consultar", data="2026-12-01"))
        self.assertEqual(
            [e["title"] for e in result["events"]], ["Anotação", "Almoço", "Jantar"]
        )
        self.assertEqual(result["selected_date"], "2026-12-01")

    async def test_holiday_failure_does_not_prevent_saving_and_never_claims_no_holidays(
        self,
    ) -> None:
        """Given a calendar backed by temporary SQLite,
        When holiday lookup fails during creation,
        Then the event is saved and holiday availability is reported as unknown.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L66-L74
        """

        async def offline(request):
            raise httpx.ReadTimeout("private-internal-message", request=request)

        service = CalendarService(
            CalendarStore(self.path), BrasilAPI(httpx.MockTransport(offline))
        )
        result = await service.execute(
            dict(acao="criar", data="2026-12-25", titulo="Evento")
        )
        self.assertTrue(result["created"])
        self.assertTrue(result["warning"])
        self.assertNotIn("private", result["warning"])
        self.assertEqual(len(result["events"]), 1)

    async def test_stale_holidays_remain_visible_on_network_error(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When refreshing a populated holiday cache fails,
        Then previous holidays remain visible.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L76-L83
        """
        await self.service.execute(dict(acao="consultar", data="2026-12-25"))
        with sqlite3.connect(self.path) as c:
            c.execute("UPDATE holidays SET fetched_at=0")
        offline = httpx.MockTransport(lambda r: httpx.Response(503))
        result = await CalendarService(
            CalendarStore(self.path), BrasilAPI(offline)
        ).execute(dict(acao="consultar", data="2026-12-25"))
        self.assertEqual(result["holidays"], [HOLIDAYS[0]])
        self.assertIn("cache", result["warning"])

    async def test_cancel_during_lookup_never_commits_later(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When the user cancels during lookup,
        Then no late transaction commits.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L85-L97
        """
        started = asyncio.Event()

        async def delayed(request):
            started.set()
            await asyncio.Event().wait()

        service = CalendarService(
            CalendarStore(self.path), BrasilAPI(httpx.MockTransport(delayed))
        )
        task = asyncio.create_task(
            service.execute(dict(acao="criar", data="2026-12-25", titulo="Não salvar"))
        )
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        result = await self.service.execute(dict(acao="consultar", data="2026-12-25"))
        self.assertEqual(result["events"], [])

    async def test_database_failure_reports_no_false_success(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When SQLite cannot save the entry,
        Then the result reports failure without confirming a save.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L99-L104
        """
        path = self.path.parent
        path.mkdir(parents=True)
        self.path.mkdir()
        with self.assertRaises(CalendarError):
            await self.service.execute(
                dict(acao="criar", data="2026-12-25", titulo="Evento")
            )

    async def test_invalid_arguments_never_touch_storage_or_network(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When an invalid request is submitted,
        Then neither storage nor the holiday service is accessed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L106-L115
        """
        for args in (
            {},
            dict(acao="excluir", data="2026-12-25"),
            dict(acao="criar", data="2026-02-29", titulo="X"),
            dict(acao="criar", data="2026-12-25", titulo=""),
            dict(acao="criar", data="2026-12-25", titulo="X", hora="25:00"),
            dict(acao="criar", data="2026-12-25", titulo="X", hora="12:99"),
            dict(acao="consultar", data="2026-12-25", titulo="X"),
            dict(acao="criar", data="2026-12-25", titulo="X", url="http://localhost"),
            dict(acao="criar", data="2026-12-25", titulo="X\x1b[31m"),
        ):
            with self.subTest(args=args), self.assertRaises(CalendarError):
                await self.service.execute(args)
        self.assertEqual(self.requests, [])
        self.assertFalse(self.path.exists())

    async def test_sql_metacharacters_remain_literal_event_text(self) -> None:
        """Given a calendar backed by temporary SQLite,
        When an event title includes SQL punctuation,
        Then its literal text is stored safely.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L117-L122
        """
        title = "Ler 'SQL'; DROP TABLE events; --"
        result = await self.service.execute(
            dict(acao="criar", data="2026-12-25", titulo=title)
        )
        self.assertEqual(result["events"][0]["title"], title)
        result = await self.service.execute(
            dict(acao="criar", data="2026-12-25", titulo="Outro")
        )
        self.assertEqual(len(result["events"]), 2)


class CalendarRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_creation_sends_persisted_result_to_screen_before_confirmation(
        self,
    ) -> None:
        """Given a routed calendar request,
        When creation commits,
        Then the panel receives the persisted result before spoken confirmation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L126-L142
        """
        args = dict(acao="criar", data="2026-12-25", titulo="Almoço", hora="12:30")
        call = dict(
            functionCall=dict(name="calendario", args=args, id="cal-1"),
            thoughtSignature="opaque",
        )
        saved = dict(id="new-event", title="Almoço", date="2026-12-25", time="12:30")
        service = SimpleNamespace(
            execute=AsyncMock(
                return_value=dict(
                    status="created",
                    created=True,
                    event_id="new-event",
                    events=[saved],
                    affected_event=saved,
                )
            )
        )
        research = backend()
        async with connection(
            [event([{"text": "Vou inventar algo"}, call])], research
        ) as (api, requests, _):
            api.calendar = service
            output = [x async for x in api.stream("Marca almoço no Natal às 12:30")]
        service.execute.assert_awaited_once_with(validate_arguments(args))
        research.search.assert_not_awaited()
        self.assertEqual(output[0]["event"], "calendar")
        self.assertEqual(output[1]["phase"], "done")
        self.assertEqual(output[1]["message"], "Evento salvo")
        self.assertIn("Anotei “Almoço”", output[-1])
        self.assertIn("25/12/2026 às 12:30", output[-1])
        self.assertEqual(len(requests), 1)

    async def test_failure_and_invalid_creation_do_not_claim_event_saved(self) -> None:
        """Given a routed calendar request,
        When creation is invalid or fails,
        Then no response claims the event was saved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L144-L151
        """
        call = dict(
            functionCall=dict(
                name="calendario",
                args=dict(acao="criar", data="2026-12-25", titulo="X"),
            )
        )
        async with connection([event([call])], None) as (api, requests, _):
            api.calendar = SimpleNamespace(
                execute=AsyncMock(side_effect=CalendarError("Não foi possível salvar."))
            )
            output = [x async for x in api.stream("Anote X no Natal")]
        self.assertEqual(output[1]["phase"], "error")
        self.assertEqual(output[-1], "Não foi possível salvar.")
        self.assertEqual(len(requests), 1)

    async def test_clarification_cannot_create_even_if_model_calls_tool(self) -> None:
        """Given a routed calendar request,
        When a clarification produces a create call,
        Then the call is rejected without changing the calendar.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L153-L160
        """
        call = dict(
            functionCall=dict(
                name="calendario",
                args=dict(acao="criar", data="2026-12-25", titulo="X"),
            )
        )
        async with connection([event([call])], None) as (api, requests, _):
            api.calendar = SimpleNamespace(execute=AsyncMock())
            with self.assertRaises(AnswerError):
                _ = [x async for x in api.stream("Lembra de...", clarify=True)]
            api.calendar.execute.assert_not_awaited()
            self.assertNotIn("calendario", str(requests[0]["tools"]))


class CalendarPipelineTests(unittest.TestCase):
    def test_calendar_does_not_trigger_web_research_audio(self) -> None:
        """Given an active voice turn,
        When a calendar tool reports progress,
        Then the research sound is not played.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L164-L184
        """
        from xupon.voice_interaction.turns.pipeline import (
            ResponseRuntime,
            Turn,
            Metrics,
        )
        from tests.support.turns import Answers, FakeHost, Voice, wait_until

        class CalendarAnswers(Answers):
            supports_response_intent = True

            async def stream(self, text, history, on_intent=None):
                on_intent("tool")
                yield dict(event="calendar", phase="searching")
                yield dict(
                    event="calendar",
                    phase="done",
                    message="Evento salvo",
                    data={"created": True},
                )
                yield "Anotei o evento no calendário."

        events = []
        runtime = ResponseRuntime(
            FakeHost(),
            CalendarAnswers(),
            Voice(),
            None,
            lambda event, **fields: events.append(dict(event=event, **fields)),
        )
        try:
            turn = Turn(8, "Anote o evento", [], Metrics(8, "/dev/null"))
            runtime.start(turn)
            self.assertTrue(
                wait_until(
                    lambda: any(e["event"] == "_response_complete" for e in events)
                )
            )
            self.assertEqual(
                [e["id"] for e in events if e["event"] == "calendar"], [8, 8]
            )
            self.assertFalse(turn.research_started.is_set())
            self.assertTrue(
                any(e["event"] == "answer" and e["phase"] == "done" for e in events)
            )
        finally:
            runtime.close()


class CalendarBrowserTests(unittest.TestCase):
    def test_superseded_reads_and_closed_browser_do_not_emit_stale_results(
        self,
    ) -> None:
        """Given a panel awaiting calendar reads,
        When a newer request replaces a read or the panel worker closes,
        Then stale results are suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_service.py#L188-L212
        """
        import threading
        from tests.support.turns import wait_until

        entered, release = threading.Event(), threading.Event()

        class Service:
            async def execute(self, args):
                if args["data"] == "2026-12-25":
                    entered.set()
                    while not release.is_set():
                        await asyncio.sleep(0.005)
                return {"selected_date": args["data"]}

        events = []
        browser = CalendarBrowser(
            lambda event, **fields: events.append(dict(event=event, **fields)),
            Service(),
        )
        self.addCleanup(browser.close)
        self.addCleanup(release.set)
        browser.submit(dict(request=1, date="2026-12-25"))
        self.assertTrue(entered.wait(1))
        browser.submit(dict(request=2, date="2027-01-25"))
        release.set()
        self.assertTrue(wait_until(lambda: bool(events)))
        self.assertEqual([e["request"] for e in events], [2])
        self.assertEqual(events[0]["data"]["selected_date"], "2027-01-25")
        browser.close()
        browser.submit(dict(request=3, date="2027-02-25"))
        self.assertEqual([e["request"] for e in events], [2])
