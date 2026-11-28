"""Behavior tests for calendar remove."""

from tests.support.people import populate
import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock
import httpx
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import (
    CalendarService,
    CalendarStore,
    confirmation,
    validate_arguments,
)
from xupon.conversation.tool_dispatch import RESPONSE_FUNCTION
from tests.support.tool_stream import connection, event
from xupon.features.people.profiles import PeopleStore
from xupon.bootstrap.reminders import people_workflow


class CalendarRemoveTests(unittest.IsolatedAsyncioTestCase):
    async def test_conflicting_calls_retry_decision_before_any_calendar_mutation(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When the model proposes conflicting calls,
        Then the decision is retried before mutating the agenda.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L20-L38
        """
        from unittest.mock import AsyncMock

        await self.add("Evento para remover")
        remove = {
            "functionCall": {
                "name": "calendario",
                "args": {"acao": "remover", "data": "2026-12-25"},
            }
        }
        clarify = {
            "functionCall": {
                "name": RESPONSE_FUNCTION,
                "args": {
                    "tipo": "esclarecimento",
                    "texto": "Você quer remover qual evento?",
                },
            }
        }
        original = self.service.execute
        self.service.execute = AsyncMock(wraps=original)
        async with connection(
            [
                event([remove, clarify]),
                event([remove]),
                event([{"text": "Evento removido."}]),
            ],
            None,
        ) as (api, requests, _):
            api.calendar = self.service
            api.people = self.people
            result = [
                item
                async for item in api.stream(
                    "Desfaça o evento do dia 25.", speaker=self.speaker
                )
            ]
        self.service.execute.assert_awaited_once()
        self.assertIn("Removi “Evento para remover”", result[-1])
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["contents"], requests[1]["contents"])
        self.assertEqual((await self.read())["events"], [])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "calendar.sqlite3"
        self.author = {"id": "deivid", "name": "Deivid"}
        self.speaker = {"phase": "known", "speaker_id": "Deivid-Souza"}
        store = populate(PeopleStore(Path(self.folder.name) / "people"))
        store.update_notifications("deivid", lambda s: s.update(status="confirmed"))
        self.people = people_workflow(store)
        transport = httpx.MockTransport(
            lambda r: httpx.Response(
                200, json=[{"date": "2026-12-25", "name": "Natal"}]
            )
        )
        self.service = CalendarService(CalendarStore(self.path), BrasilAPI(transport))

    async def add(self, title="Almoço em família", hour="", day="2026-12-25"):
        return await self.service.execute(
            dict(acao="criar", data=day, titulo=title, hora=hour), author=self.author
        )

    async def read(self):
        return await self.service.execute(
            dict(acao="consultar", data="2026-12-25"), author=self.author
        )

    async def test_removes_only_matched_event_and_preserves_holiday_after_restart(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When a matching personal event is deleted,
        Then only that record disappears and holidays survive a restart.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L58-L70
        """
        await self.add(hour="12:30")
        await self.add("Jantar", "20:00")
        await self.add("Viagem", day="2026-12-26")
        result = await self.service.execute(
            dict(acao="remover", data="2026-12-25", titulo="almoco", hora="12:30"),
            author=self.author,
        )
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(result["affected_event"]["title"], "Almoço em família")
        self.assertEqual([e["title"] for e in result["events"]], ["Jantar", "Viagem"])
        self.assertEqual(result["holidays"], [{"date": "2026-12-25", "name": "Natal"}])
        self.assertIn("Removi", confirmation(result))
        reopened = CalendarService(
            CalendarStore(self.path), self.service.holiday_source
        )
        result = await reopened.execute(dict(acao="consultar", data="2026-12-25"))
        self.assertEqual(len(result["events"]), 2)

    async def test_ambiguous_title_never_deletes_and_time_can_disambiguate(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When two records have similar titles,
        Then removal waits for clarification and can be narrowed by time.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L72-L82
        """
        morning = await self.add("Consulta", "09:00")
        afternoon = await self.add("Consulta", "15:00")
        ambiguous = await self.service.execute(
            dict(acao="remover", data="2026-12-25", titulo="Consulta"),
            author=self.author,
        )
        self.assertEqual(ambiguous["status"], "ambiguous")
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertEqual(len((await self.read())["events"]), 2)
        self.assertIsNone(confirmation(ambiguous))
        removed = await self.service.execute(
            dict(acao="remover", data="2026-12-25", titulo="Consulta", hora="15:00"),
            author=self.author,
        )
        self.assertEqual(removed["event_id"], afternoon["event_id"])
        self.assertEqual([e["id"] for e in removed["events"]], [morning["event_id"]])

    async def test_date_only_requires_exactly_one_event_and_repeated_removal_is_not_found(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When only a date is supplied,
        Then deletion requires one match and a retry reports the record missing.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L84-L94
        """
        await self.add("Pão")
        await self.add("Leite")
        ambiguous = await self.service.execute(
            dict(acao="remover", data="2026-12-25"), author=self.author
        )
        self.assertEqual(ambiguous["status"], "ambiguous")
        await self.service.execute(
            dict(acao="remover", data="2026-12-25", titulo="Pão"), author=self.author
        )
        result = await self.service.execute(
            dict(acao="remover", data="2026-12-25"), author=self.author
        )
        self.assertEqual(result["affected_event"]["title"], "Leite")
        repeat = await self.service.execute(
            dict(acao="remover", data="2026-12-25"), author=self.author
        )
        self.assertEqual(repeat["status"], "not_found")
        self.assertIsNone(confirmation(repeat))

    async def test_wrong_id_or_date_never_falls_back_to_another_match(self) -> None:
        """Given a calendar request that can remove saved entries,
        When the provided ID or date does not match,
        Then another matching title cannot be deleted instead.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L96-L102
        """
        created = await self.add()
        for args in (
            dict(id="nonexistent"),
            dict(id=created["event_id"], data="2026-12-26"),
            dict(id=created["event_id"], titulo="Outro"),
        ):
            result = await self.service.execute(
                dict(acao="remover", **{"data": "2026-12-25", **args}),
                author=self.author,
            )
            self.assertEqual(result["status"], "not_found")
            self.assertEqual(len((await self.read())["events"]), 1)

    async def test_all_day_filter_and_explicit_id(self) -> None:
        """Given a calendar request that can remove saved entries,
        When an explicit ID or an all-day filter is supplied,
        Then only a record satisfying the requested criteria is selected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L104-L111
        """
        all_day = await self.add("Revisão")
        timed = await self.add("Revisão", "10:00")
        result = await self.service.execute(
            dict(
                acao="remover", data="2026-12-25", titulo="Revisão", hora="dia inteiro"
            ),
            author=self.author,
        )
        self.assertEqual(result["event_id"], all_day["event_id"])
        self.assertEqual(len(result["events"]), 1)
        result = await self.service.execute(
            dict(acao="remover", data="2026-12-25", id=timed["event_id"]),
            author=self.author,
        )
        self.assertEqual(result["events"], [])

    async def test_cancelled_removal_cannot_delete_later(self) -> None:
        """Given a calendar request that can remove saved entries,
        When the request is cancelled before mutation,
        Then a delayed task cannot delete the event.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L113-L126
        """
        await self.add()
        entered = asyncio.Event()

        async def wait(year):
            entered.set()
            await asyncio.Event().wait()

        self.service.holidays = wait
        task = asyncio.create_task(
            self.service.execute(
                dict(acao="remover", data="2026-12-25"), author=self.author
            )
        )
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        result = self.service.store.apply_and_read(
            validate_arguments(dict(acao="consultar", data="2026-12-25"))
        )
        self.assertEqual(len(result["events"]), 1)

    async def test_confirmation_comes_from_saved_record_without_second_llm_request(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When a deletion commits,
        Then confirmation uses the saved record without another model request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L128-L139
        """
        args = dict(acao="criar", data="2026-12-25", titulo="Coisa importante")
        call = dict(
            functionCall=dict(name="calendario", args=args, id="operation-1"),
            thoughtSignature="signature",
        )
        self.service.execute = AsyncMock(wraps=self.service.execute)
        async with connection([event([call])], None) as (api, requests, _):
            api.calendar = self.service
            api.people = self.people
            output = [
                item
                async for item in api.stream(
                    "Salva uma data importante", speaker=self.speaker
                )
            ]
        self.service.execute.assert_awaited_once()
        self.assertIn("Anotei “Coisa importante”", output[-1])
        self.assertIn("25/12/2026", output[-1])
        self.assertEqual(len(requests), 1)

    async def test_consultation_cannot_be_rewritten_as_successful_removal(self) -> None:
        """Given a calendar request that can remove saved entries,
        When a consultation succeeds,
        Then its result cannot be reported as a successful deletion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L141-L152
        """
        await self.add()
        call = dict(
            functionCall=dict(
                name="calendario", args=dict(acao="consultar", data="2026-12-25")
            )
        )
        lie = dict(
            functionCall=dict(
                name=RESPONSE_FUNCTION,
                args=dict(tipo="resposta", texto="Removi o evento."),
            )
        )
        async with connection([event([call]), event([lie])], None) as (
            api,
            requests,
            _,
        ):
            api.calendar = self.service
            api.people = self.people
            output = [
                item
                async for item in api.stream("Apague o evento", speaker=self.speaker)
            ]
        self.assertEqual(len(requests), 1)
        self.assertIn("Eventos em 25/12/2026:", output[-1])
        self.assertNotIn("Removi", output[-1])
        self.assertEqual(len((await self.read())["events"]), 1)

    async def test_successful_delete_is_still_acknowledged_if_final_llm_reply_fails(
        self,
    ) -> None:
        """Given a calendar request that can remove saved entries,
        When the writer fails after deletion,
        Then the user still receives acknowledgement of the committed change.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_remove.py#L154-L162
        """
        await self.add()
        call = dict(
            functionCall=dict(
                name="calendario", args=dict(acao="remover", data="2026-12-25")
            )
        )
        async with connection([event([call]), event([])], None) as (api, _, _):
            api.calendar = self.service
            api.people = self.people
            output = [
                item
                async for item in api.stream("Apague esse evento", speaker=self.speaker)
            ]
        self.assertIn("Removi", output[-1])
        self.assertEqual((await self.read())["events"], [])
