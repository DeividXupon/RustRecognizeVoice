"""Exercise typed turn ownership and recoverable failures at the request boundary."""

from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from tests.support.request_steps import (
    ScriptedModel,
    assessment,
    intent,
    lookup,
    policy,
    resolved,
)
from xupon.bootstrap.regional import message
from xupon.conversation.ports import KEYBOARD_SCOPE
from xupon.conversation.requests.contracts import Input
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.requests.semantics import Semantics
from xupon.conversation.routing.batch import BatchRoutedAnswers
from xupon.conversation.tools import ToolServices
from xupon.storage import telemetry
from xupon.storage.context import ensure_turn
from xupon.storage.database import Database
from xupon.storage.lifecycle import begin_run
from xupon.storage.migration import initialize
from xupon.storage.requests import RequestJournal

QUESTION = "Look up weekend hours."
REPLY = "The museum opens at 10."
EVIDENCE = {
    "text": REPLY,
    "sources": [{"title": "Museum", "url": "https://example.org/museum"}],
}


class RequestRegressionTests(unittest.IsolatedAsyncioTestCase):
    """Keep tool dispatch and visible replies observable during model recovery."""

    def database(self):
        """Create one active conversation in a disposable installation."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        database = Database(Path(folder.name))
        initialize(database)
        now = time.time()
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO conversation_sessions VALUES ('fixture',?,?)",
                (now, now + 120),
            )
        return database

    def test_reused_batch_runner_keeps_each_worker_turn_id(self):
        """Given a reused batch generator and three worker turn bindings,
        When each answer reads the current telemetry context,
        Then it observes its own turn ID throughout generation.

        Source: docs/engineering/intent-routing.md#replay-protection
        """

        async def stream(*args, **kwargs):
            """Return only the current turn binding from inside the retained event loop."""
            yield str(telemetry.turn.get())

        async def close():
            """Allow the worker to release the retained event loop."""

        api = SimpleNamespace(
            structured_reply=None,
            project=None,
            supports_request_context=True,
            stream=stream,
            aclose=close,
        )
        batch = BatchRoutedAnswers(api)
        self.addCleanup(batch.close)
        observed = []
        for number in (1, 2, 3):
            with telemetry.in_turn(number):
                observed.append(batch.generate(QUESTION, threading.Event())[0])
        self.assertEqual(observed, ["1", "2", "3"])

    async def test_keyboard_history_preserves_typed_turns_without_using_spoken_content(
        self,
    ):
        """Given an active session containing older keyboard and spoken turns,
        When a keyboard follow-up reaches the production orchestrator,
        Then it resolves and answers from the keyboard history alone.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        database = self.database()
        journal = RequestJournal(database)
        keys = ("older-text", "older-voice")
        for key, owner in zip(keys, ("", "fixture-speaker"), strict=True):
            await journal.create(
                key,
                session_id="fixture",
                owner=owner,
                original_message=key,
                max_replans=0,
                turn_key=key,
            )
        begin_run(database, "older-run", "older-run", "fixture", "legacy")
        with database.transaction() as conn:
            metric = ensure_turn(conn, "older-run", 1, time.time())
            conn.execute("UPDATE turn_metrics SET trigger='text' WHERE id=?", (metric,))
            conn.execute(
                "UPDATE request_turns SET metrics_id=? WHERE turn_key=?",
                (metric, keys[0]),
            )
        history = [
            {
                "role": "user",
                "text": "My fictional code is FIXTURE-OLD.",
                "turn_id": keys[0],
            },
            {"role": "model", "text": "Got it.", "turn_id": keys[0]},
            {
                "role": "user",
                "text": "Spoken landmark SPOKEN-MARKER.",
                "turn_id": keys[1],
            },
            {"role": "model", "text": "Spoken reply", "turn_id": keys[1]},
        ]
        question = "What was the code?"
        model = ScriptedModel(
            ("context_resolver", resolved(question, ids=[keys[0]])),
            ("understand_intent", intent("Identify the code")),
            ("decide_policy", policy("respond", {"focus": "Return the code"})),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, journal=journal)
        self.addAsyncCleanup(app.aclose)
        writer_history = []

        async def write(text, evidence):
            """Return only the code found in the selected history."""
            self.assertIn("FIXTURE-OLD", repr(writer_history))
            self.assertNotIn("SPOKEN-MARKER", repr(writer_history))
            yield "FIXTURE-OLD"

        self.assertEqual(
            [
                event
                async for event in app.stream(
                    question,
                    writer=write,
                    services=ToolServices(),
                    conversation_id="fixture",
                    turn_id="current",
                    source="text",
                    history=history,
                    on_writer_history=writer_history.extend,
                )
            ],
            ["FIXTURE-OLD"],
        )
        self.assertNotIn("SPOKEN-MARKER", repr(model.calls))
        for name, payload in model.calls:
            if name in {"decide_policy", "evaluate_result"}:
                self.assertIn("FIXTURE-OLD", repr(payload["history"]))
        self.assertEqual(
            (await journal.history_owners("fixture"))["current"], KEYBOARD_SCOPE
        )

    async def test_keyboard_clarification_resumes_without_speaker_authority(self):
        """Given a keyboard request suspended for a date,
        When the keyboard user supplies it in the same session after reopening the router,
        Then the request resumes without granting the authority of a recognized speaker.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        journal = RequestJournal(self.database())
        first = RequestOrchestrator(
            ScriptedModel(
                ("understand_intent", intent("Check the museum hours")),
                ("decide_policy", policy("clarify", {"question": "Which day?"})),
            ),
            journal=journal,
        )
        search = AsyncMock(return_value=EVIDENCE)
        services = ToolServices(research=SimpleNamespace(search=search))

        async def write(text, evidence):
            """Render the public result of the resumed read."""
            yield REPLY

        options = dict(
            writer=write, services=services, conversation_id="fixture", source="text"
        )
        first_reply = [
            event
            async for event in first.stream(
                "Look up museum hours.", turn_id="one", **options
            )
        ]
        self.assertEqual(first_reply, ["Which day?"])
        pending = await journal.load_pending("fixture", KEYBOARD_SCOPE)
        self.assertIsNotNone(pending)
        self.assertIsNone(await journal.load_pending("fixture", ""))
        await first.aclose()
        model = ScriptedModel(
            (
                "context_resolver",
                resolved(
                    "Look up Monday museum hours.",
                    resumes=True,
                    refs=[
                        {
                            "reference": "Sunday",
                            "value": "Monday",
                            "source": "pending_request",
                            "source_id": "pending",
                        }
                    ],
                ),
            ),
            ("context_resolver", resolved("Sunday", resumes=True)),
            ("understand_intent", intent("Check Sunday hours")),
            ("decide_policy", lookup("Museum Sunday hours", "Sunday")),
            ("evaluate_result", assessment(True)),
        )
        second = RequestOrchestrator(model, journal=journal)
        self.addAsyncCleanup(second.aclose)
        reply = [
            event async for event in second.stream("Sunday", turn_id="two", **options)
        ]
        self.assertEqual(reply[-1], REPLY)
        search.assert_awaited_once()
        self.assertFalse(model.calls[3][1]["permissions"]["speaker_recognized"])
        with journal.database.connect(readonly=True) as conn:
            bound = conn.execute(
                "SELECT request_id FROM request_turns WHERE turn_key='two'"
            ).fetchone()
        self.assertEqual(bound[0], pending.request_id)

    async def test_invalid_keyboard_rewrite_preserves_literal_question_and_eligible_excerpt(
        self,
    ):
        """Given a keyboard follow-up and a model rewrite with invented provenance,
        When the context parser rejects that rewrite,
        Then understanding receives the original question and the eligible excerpt.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        question = "What was the previous code?"
        history = [
            {
                "id": "typed",
                "question": "The code is FIXTURE-OLD.",
                "answer": "Recorded.",
            }
        ]
        model = ScriptedModel(
            (
                "context_resolver",
                resolved(
                    "What was the code FIXTURE-UNKNOWN?",
                    ids=["typed"],
                    refs=[
                        {
                            "reference": "previous",
                            "value": "FIXTURE-UNKNOWN",
                            "source": "conversation_history",
                            "source_id": "typed",
                        }
                    ],
                ),
            ),
            ("understand_intent", intent("Recall the previous code")),
        )
        semantics = Semantics(model)
        resolution = await semantics.resolve(
            Input(question, question, "text"), history, "", None
        )
        self.assertEqual(resolution.resolved_message, question)
        self.assertEqual(resolution.resolved_references, ())
        self.assertEqual(resolution.history_ids, ("typed",))
        await semantics.understand(resolution, history, "", None)
        self.assertEqual(model.calls[-1][1]["history"], history)
        self.assertNotIn("FIXTURE-UNKNOWN", str(model.calls[-1]))

    async def collect_lookup(self, model, *, max_replans=0):
        """Run the normal request stream against one observable public search service."""
        search = AsyncMock(return_value=EVIDENCE)

        async def write(text, evidence):
            """Provide a grounded answer for use by the evaluator."""
            yield REPLY

        app = RequestOrchestrator(model, max_replans=max_replans)
        self.addAsyncCleanup(app.aclose)
        response = [
            part
            async for part in app.stream(
                QUESTION,
                writer=write,
                services=ToolServices(research=SimpleNamespace(search=search)),
            )
        ]
        return response, search

    async def test_successful_lookup_evaluates_a_written_candidate(self):
        """Given a successful public lookup with enough evidence to draft an answer,
        When the request reaches evaluation,
        Then the first assessment receives the written candidate and the read runs once.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        observed = []

        class Model(ScriptedModel):
            async def complete_structured(self, operation, system, payload, schema):
                """Require a candidate before judging the supplied lookup result."""
                if operation == "evaluate_result":
                    observed.append(payload["candidate"])
                    return assessment(
                        bool(payload["candidate"]), replan=not payload["candidate"]
                    )
                return await super().complete_structured(
                    operation, system, payload, schema
                )

        model = Model(
            ("understand_intent", intent("Find hours")),
            ("decide_policy", lookup("Museum weekend hours", QUESTION)),
        )
        response, search = await self.collect_lookup(model)
        self.assertEqual(response[-1], REPLY)
        self.assertEqual(observed, [REPLY])
        search.assert_awaited_once()

    async def test_unquoted_plan_can_be_repaired_before_dispatch(self):
        """Given an invented quote in a model's first lookup proposal,
        When the model returns a corrected original quote,
        Then only the verified lookup runs and its result is used for the reply.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        model = ScriptedModel(
            ("understand_intent", intent("Find hours")),
            ("decide_policy", lookup("Wrong query", "...weekend hours")),
            ("decide_policy", lookup("Museum weekend hours", QUESTION)),
            ("evaluate_result", assessment(True)),
        )
        response, search = await self.collect_lookup(model)
        self.assertEqual(response[-1], REPLY)
        search.assert_awaited_once()
        self.assertIn("Museum weekend hours", search.await_args.args)

    async def test_unsupported_read_answer_is_revised_without_another_lookup(self):
        """Given a valid lookup and an initial answer with an unsupported claim,
        When a corrected answer is evaluated against the same evidence,
        Then the corrected answer alone is released and the lookup runs once.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        search = AsyncMock(return_value=EVIDENCE)
        model = ScriptedModel(
            ("understand_intent", intent("Find hours")),
            ("decide_policy", lookup("Museum weekend hours", QUESTION)),
            ("evaluate_result", {**assessment(False), "feedback": "Omit the fee."}),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, max_replans=0)
        self.addAsyncCleanup(app.aclose)

        async def write(text, evidence):
            """Simulate a correction based on the recorded assessment."""
            yield REPLY if evidence.get("draft_feedback") else REPLY + " Entry is free."

        result = [
            item
            async for item in app.stream(
                QUESTION,
                writer=write,
                services=ToolServices(research=SimpleNamespace(search=search)),
            )
        ]
        self.assertEqual([item for item in result if isinstance(item, str)], [REPLY])
        self.assertFalse(model.responses)
        search.assert_awaited_once()

    async def test_stale_conversation_answer_is_revised_without_tools(self):
        """Given a user correction to a conversational fact and a stale first draft,
        When the evaluator rejects the old value,
        Then only the revised reply is published, with no tool dispatch or replan.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        question = "The project's code is now FIXTURE-NEW. What is the current code?"
        model = ScriptedModel(
            (
                "understand_intent",
                intent("Apply the conversational correction", "conversation"),
            ),
            ("decide_policy", policy("respond", {"focus": "Report the project code"})),
            ("evaluate_result", {**assessment(True), "candidate_supported": False}),
            ("evaluate_result", {**assessment(False), "feedback": "Use FIXTURE-NEW."}),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, max_replans=0)
        self.addAsyncCleanup(app.aclose)

        async def write(text, evidence):
            """Simulate replacing the stale value on receipt of evaluator feedback."""
            self.assertEqual(evidence["outcomes"], [])
            yield "FIXTURE-NEW" if evidence.get("draft_feedback") else "FIXTURE-OLD"

        result = [
            item
            async for item in app.stream(
                question, writer=write, services=ToolServices()
            )
        ]
        self.assertEqual(result, ["FIXTURE-NEW"])
        self.assertFalse(model.responses)
        self.assertEqual(
            model.calls[-2][1]["validation_feedback"], "Inconsistent evaluation"
        )

    async def test_explicit_cancellation_only_closes_the_pending_request(self):
        """Given a typed request awaiting its date,
        When the user asks to cancel it and preserve the calendar,
        Then local cancellation closes that request without consulting a model or tool.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        journal = RequestJournal(self.database())
        model = ScriptedModel(
            ("understand_intent", intent("Schedule an appointment", "action")),
            ("decide_policy", policy("clarify", {"question": "Which date?"})),
        )
        app = RequestOrchestrator(model, journal=journal)
        self.addAsyncCleanup(app.aclose)

        async def write(text, evidence):
            """The clarification and cancellation need no model-written answer."""
            self.fail("Writer called on a request control")
            yield ""

        options = dict(
            writer=write,
            services=ToolServices(),
            conversation_id="fixture",
            source="text",
        )
        clarification = [
            item
            async for item in app.stream(
                "Schedule an appointment.", turn_id="one", **options
            )
        ]
        self.assertEqual(clarification, ["Which date?"])
        pending = await journal.load_pending("fixture", KEYBOARD_SCOPE)
        self.assertIsNotNone(pending)
        question = "Cancele a solicitação pendente. Não crie nem apague nenhum evento."
        for turn, key in (
            ("two", "request.cancelled"),
            ("three", "request.no_pending"),
        ):
            reply = [
                item async for item in app.stream(question, turn_id=turn, **options)
            ]
            self.assertEqual(reply, [message(key, spoken=True)])
        self.assertIsNone(await journal.load_pending("fixture", KEYBOARD_SCOPE))
        self.assertEqual(
            [call[0] for call in model.calls], ["understand_intent", "decide_policy"]
        )
