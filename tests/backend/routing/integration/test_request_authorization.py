"""Exercise grounded request authorization using the installed household and calendar."""

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from tests.support.people import TEST_SECRET, populate, recording_publisher
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.routing.replies import RoutedAnswers
from xupon.conversation.tools import ToolServices
from xupon.features.calendar.service import CalendarService, CalendarStore
from xupon.features.people.registration import Interview
from xupon.features.people.sqlite_store import SQLitePeopleStore
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleWorkflow
from xupon.features.reminders.onboarding import NtfyOnboarding
from xupon.storage import context
from xupon.storage.database import Database, activate, current
from xupon.storage.migration import initialize
from xupon.storage.requests import RequestJournal

_OWNER = {"phase": "known", "speaker_id": "Deivid-Souza"}
_DATE = "2030-12-25"


class CalendarModel:
    """Return controlled model decisions through the worker's structured-model port."""

    def __init__(self):
        self.operations = []
        self.inputs = []
        self.arguments = {}
        self.quote = ""
        self.tool = "calendario"

    async def complete_structured(self, operation, system, payload, schema):
        """Provide a synthetic proposal and never receive an actual passphrase."""
        self.operations.append(operation)
        self.inputs.append(payload)
        text = payload["normalized_message"] if operation == "context_resolver" else ""
        if operation == "context_resolver":
            return {
                "resolved_message": text,
                "resolved_references": [],
                "relevant_context": {"current_topic": "", "history_ids": []},
                "unresolved_references": [],
                "resumes_pending": False,
            }
        if operation == "understand_intent":
            return {
                "goal": "Apply the requested calendar edit",
                "intent": "action",
                "explicit_requirements": ["Apply one calendar action"],
                "entities": {},
                "constraints": [],
                "preferences": [],
                "implicit_inferences": [],
            }
        if operation == "decide_policy":
            return {
                "decision": "execute_tool",
                "action": {
                    "tool": self.tool,
                    "source_quote": self.quote,
                    "arguments": self.arguments,
                },
                "ambiguity": {"blocking": False, "missing_required_information": []},
                "assumptions": [],
                "risk": {"action_risk": "low", "wrong_assumption_cost": "low"},
                "reason": "Synthetic tool decision",
            }
        if operation == "evaluate_result":
            return {
                "goal_satisfied": False,
                "requirements_satisfied": [],
                "unmet_requirements": [0],
                "reason": "No verified effect",
                "can_replan": False,
                "decision": "finalize",
                "feedback": "",
                "candidate_supported": False,
            }
        raise AssertionError(operation)

    async def aclose(self):
        """Close the synthetic model."""


class CalendarWriter:
    """Provide bounded wording for any non-deterministic response."""

    async def write(self, text, history, evidence=None, *, preferences=""):
        """Return a generic candidate for blocked or incomplete actions."""
        yield "No action was confirmed."

    async def aclose(self):
        """Close the synthetic writer."""


class RequestAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    """Verify actual PeopleWorkflow grants and SQLite effects through voice admission."""

    def setUp(self):
        """Create isolated installation data and use synthetic external transports."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Database(Path(folder.name))
        initialize(self.database)
        self.addCleanup(activate, current())
        activate(self.database)
        self.session = "a" * 32
        now = time.time()
        self.enterContext(
            patch.object(context, "_live_session", (self.session, now, now + 120))
        )
        with self.database.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_sessions VALUES (?,?,?)",
                (self.session, now, now + 120),
            )
        self.store = populate(SQLitePeopleStore(self.database))
        self.sent = []
        self.people = PeopleWorkflow(
            self.store,
            NtfyOnboarding(self.store, recording_publisher(self.sent)),
        )
        self.calendar = CalendarService(CalendarStore())
        self.model = CalendarModel()
        self.app = RoutedAnswers(
            RequestOrchestrator(
                self.model, max_replans=0, journal=RequestJournal(self.database)
            ),
            CalendarWriter(),
            ToolServices(calendar=self.calendar),
            self.people,
        )
        self.addAsyncCleanup(self.app.aclose)

    async def turn(
        self, number, text, *, arguments=None, quote=None, speaker=None, history=()
    ):
        """Drive one final text turn through the same entry point as both audio paths."""
        if arguments is not None:
            self.model.arguments = arguments
            self.model.quote = quote or text
        return [
            item
            async for item in self.app.stream(
                text,
                history,
                conversation_id=self.session,
                turn_id=number,
                speaker=None if speaker is None else copy.deepcopy(speaker),
            )
        ]

    def events(self):
        """Read committed calendar rows without trusting any generated wording."""
        with self.database.connect(readonly=True) as conn:
            return [
                tuple(value)
                for value in conn.execute(
                    "SELECT title,author_id FROM events ORDER BY title",
                )
            ]

    async def test_explicit_calendar_operations_require_no_extra_confirmation(self):
        """Given an identified authorized speaker,
        When the speaker explicitly creates, deletes one event and clears a dated scope,
        Then each operation commits on its first turn and the other owner's event remains.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        await self.calendar.execute(
            {"acao": "criar", "data": _DATE, "titulo": "Leave alone"},
            author={"id": "jessica", "name": "Jessica"},
        )
        first = await self.turn(
            1,
            f"Crie Almoço em {_DATE}.",
            speaker=_OWNER,
            arguments={"acao": "criar", "data": _DATE, "titulo": "Almoço"},
        )
        self.assertEqual(
            self.events(), [("Almoço", "deivid"), ("Leave alone", "jessica")]
        )
        second = await self.turn(
            2,
            f"Remova Almoço em {_DATE}.",
            speaker=_OWNER,
            arguments={"acao": "remover", "data": _DATE, "titulo": "Almoço"},
        )
        self.assertEqual(self.events(), [("Leave alone", "jessica")])
        for title in ("Lanche", "Jantar"):
            await self.calendar.execute(
                {"acao": "criar", "data": _DATE, "titulo": title},
                author={"id": "deivid", "name": "Deivid"},
            )
        third = await self.turn(
            3,
            f"Remova todos os meus eventos de {_DATE}.",
            speaker=_OWNER,
            arguments={"acao": "remover_todos", "data": _DATE, "escopo": "dia"},
        )
        self.assertEqual(self.events(), [("Leave alone", "jessica")])
        for output in (first, second, third):
            self.assertTrue(
                any(
                    isinstance(item, dict) and item.get("phase") == "done"
                    for item in output
                )
            )
        with self.database.connect(readonly=True) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM request_events WHERE stage='effect_claim' AND outcome='committed'"
                ).fetchone()[0],
                3,
            )

    async def test_reported_negated_and_broadened_deletion_do_not_dispatch(self):
        """Given several correctly scoped calendar items,
        When a model proposes effects from a quotation, negation, report, or narrower request,
        Then the assistant sends no tool call and the calendar is unchanged.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        await self.calendar.execute(
            {"acao": "criar", "data": _DATE, "titulo": "Almoço"},
            author={"id": "deivid", "name": "Deivid"},
        )
        request = f"remova Almoço em {_DATE}"
        narrow = {"acao": "remover", "data": _DATE, "titulo": "Almoço"}
        broad = {"acao": "remover_todos", "data": _DATE, "escopo": "agenda"}
        scenarios = (
            (f"Não {request}.", request, narrow),
            (f"Ana disse para eu {request}.", request, narrow),
            (f"Leia a frase “{request}”.", request, narrow),
            (f"Explique como {request}.", request, narrow),
            (
                f"Remova todos os meus eventos em {_DATE}.",
                f"Remova todos os meus eventos em {_DATE}",
                broad,
            ),
            (f"Remova Almoço em {_DATE}.", f"Remova Almoço em {_DATE}", broad),
            (
                "Remova todos os eventos de novembro.",
                "Remova todos os eventos de novembro",
                {"acao": "remover_todos", "data": _DATE, "escopo": "mes"},
            ),
            (
                "Remova todos os eventos de hoje.",
                "Remova todos os eventos de hoje",
                {"acao": "remover_todos", "data": _DATE, "escopo": "dia"},
            ),
        )
        for number, (text, quote, arguments) in enumerate(scenarios, 1):
            with self.subTest(text=text):
                events = await self.turn(
                    number, text, speaker=_OWNER, arguments=arguments, quote=quote
                )
                self.assertFalse(
                    any(
                        isinstance(item, dict) and item.get("event") == "calendar"
                        for item in events
                    )
                )
                self.assertEqual(self.events(), [("Almoço", "deivid")])

    async def test_web_denial_blocks_a_cropped_policy_quote_but_not_negated_content(
        self,
    ):
        """Given a model that proposes a web call despite an explicit denial,
        When the quoted proposal omits the denial or an actual lookup describes negated content,
        Then only the affirmative lookup reaches the provider.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        research = AsyncMock()
        research.search.return_value = {"text": "", "sources": []}
        self.app.services = ToolServices(calendar=self.calendar, research=research)
        self.model.tool = "consultar_web"
        query = {"consulta": "Museum opening hours"}
        cases = (
            ("Não pesquise os horários do museu.", "pesquise os horários do museu"),
            ("Don't look this up.", "look this up"),
            ("Responda de cabeça, sem pesquisar.", "Responda de cabeça"),
            ("Não pesquise. Explique o que é pesquisar.", "pesquisar"),
        )
        for number, (text, quote) in enumerate(cases, 1):
            with self.subTest(text=text):
                await self.turn(
                    number, text, arguments=query, quote=quote, speaker=_OWNER
                )
                research.search.assert_not_awaited()

        text = "Pesquise documentos que orientam a não procurar dados pessoais."
        await self.turn(5, text, arguments=query, speaker=_OWNER)
        research.search.assert_awaited_once()
        text = "Não pesquise fotografias. Pesquise os horários do museu."
        await self.turn(
            6,
            text,
            arguments=query,
            quote="Pesquise os horários do museu",
            speaker=_OWNER,
        )
        self.assertEqual(research.search.await_count, 2)

    async def test_calendar_creation_requires_a_matching_original_command(self):
        """Given a model that proposes an event based on unrelated original wording,
        When the speaker asks for forecast, agenda information, or a recipe,
        Then the calendar receives no mutation despite the model's action intent.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        cases = (
            ("Como está o clima?", "Consulta"),
            ("Como está minha agenda?", "Agenda"),
            ("Como crio um evento chamado Almoço?", "Almoço"),
            ("Crie uma receita de sopa.", "Reunião"),
            ("Crie uma receita de sopa.", "Receita de sopa"),
            ("Remova Almoço do calendário.", "Almoço"),
        )
        for number, (text, title) in enumerate(cases, 1):
            with self.subTest(text=text):
                output = await self.turn(
                    number,
                    text,
                    speaker=_OWNER,
                    arguments={"acao": "criar", "titulo": title, "data": _DATE},
                )
                self.assertFalse(
                    any(
                        isinstance(item, dict) and item.get("event") == "calendar"
                        for item in output
                    )
                )
        self.assertEqual(self.events(), [])

    async def test_pending_notification_receipt_yes_uses_domain_without_model(self):
        """Given a scheduled test and its exact receipt question,
        When the recognized speaker replies yes before and after the delivery time,
        Then only the due test is confirmed, with no model calls for either reply.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        now = [time.time()]
        self.store.clock = self.people.notifications.clock = lambda: now[0]
        await self.people.notifications.start(self.store.get("deivid"))
        self.model.tool = NOTIFICATION_FUNCTION
        arguments = {"acao": "confirmar_recebimento"}
        prompt = [
            {"role": "model", "text": "Você recebeu a notificação de teste no ntfy?"}
        ]
        await self.turn(1, "Sim.", speaker=_OWNER, arguments=arguments, history=prompt)
        status = self.store.get("deivid")["notifications"]
        self.assertNotEqual(status.get("status"), "confirmed")
        self.assertEqual(self.model.operations, [])
        now[0] += 601
        await self.turn(2, "Sim.", speaker=_OWNER, history=prompt)
        status = self.store.get("deivid")["notifications"]
        self.assertEqual(status.get("status"), "confirmed")
        self.assertEqual(self.model.operations, [])
        self.assertEqual(len(self.sent), 1)

    async def test_clarification_and_private_grant_share_one_request_and_cannot_replay(
        self,
    ):
        """Given a suspended calendar creation that requires a verified author,
        When identity and the sealed passphrase grant arrive and a copy is reused,
        Then the original request completes once, without exposing the passphrase to a model.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        initial = await self.turn(
            1,
            f"Crie Almoço em {_DATE}.",
            arguments={"acao": "criar", "data": _DATE, "titulo": "Almoço"},
        )
        self.assertEqual(self.events(), [])
        following = await self.turn(
            2,
            "Sou Jessica.",
            history=[{"role": "model", "text": initial[-1]}],
        )
        event = next(
            item
            for item in following
            if isinstance(item, dict) and item.get("event") == "secret_required"
        )
        interview = Interview(self.store)
        interview.challenge_for(event["profile_id"], event["call"], event["session"])
        verified = {}
        self.assertIsNone(interview.answer(TEST_SECRET, verified, self.session))
        await self.turn(3, "Pedido autorizado.", speaker=verified)
        self.assertEqual(self.events(), [("Almoço", "jessica")])
        repeated = await self.turn(4, "Pedido autorizado.", speaker=verified)
        self.assertFalse(
            any(
                isinstance(item, dict) and item.get("event") == "calendar"
                for item in repeated
            )
        )
        self.assertNotIn(TEST_SECRET, json.dumps(self.model.inputs, ensure_ascii=False))
        with self.database.connect(readonly=True) as conn:
            linked = conn.execute(
                "SELECT COUNT(*) FROM request_turns WHERE request_id=(SELECT id FROM requests ORDER BY started_at LIMIT 1)"
            ).fetchone()[0]
            self.assertEqual(linked, 3)
