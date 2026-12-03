"""Exercise the objective-oriented flow with the production journal and synthetic models."""

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from tests.support.request_steps import (
    ScriptedModel,
    assessment,
    intent,
    lookup,
    policy,
    resolved,
)
from xupon.conversation.requests.contracts import Input, RequestError
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.requests.semantics import history_pairs, parse_context
from xupon.conversation.tools import ToolServices
from xupon.storage.database import Database
from xupon.storage.migration import initialize
from xupon.storage.requests import RequestJournal


class RequestFlowTests(unittest.IsolatedAsyncioTestCase):
    """Verify that requests keep context, evidence and attempt limits in SQLite."""

    def setUp(self):
        """Create a disposable installation with an active session."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.database = Database(Path(scratch.name))
        initialize(self.database)
        now = time.time()
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO conversation_sessions VALUES ('session',?,?)",
                (now, now + 180),
            )
        self.journal = RequestJournal(self.database)
        self.search = AsyncMock(
            return_value={
                "text": "Critics scored the title 87.",
                "sources": [{"title": "Reviews", "url": "https://example.org/review"}],
            }
        )
        self.written = []

    async def write(self, text, evidence):
        """Return a fixed test candidate without speaking it."""
        self.written.append((text, evidence))
        yield "Critics scored the title 87."

    async def collect(self, app, text, turn="1", **options):
        """Collect the same stream that supplies the two voice pipelines."""
        return [
            item
            async for item in app.stream(
                text,
                writer=self.write,
                services=ToolServices(research=Mock(search=self.search)),
                conversation_id="session",
                turn_id=turn,
                speaker={"phase": "known", "speaker_id": "owner"},
                **options,
            )
        ]

    def events(self, stage):
        """Read persisted evidence for a stage while its session is active."""
        with self.database.connect(readonly=True) as connection:
            return [
                (row["request_id"], json.loads(row["payload"]))
                for row in connection.execute(
                    "SELECT request_id,payload FROM request_events WHERE stage=? ORDER BY id",
                    (stage,),
                )
            ]

    async def test_contextual_search_replans_from_empty_evidence_and_preserves_original(
        self,
    ):
        """Given a grounded pronoun and an empty search,
        When another viable search returns a score,
        Then the journal retains each stage output and attributes both strategies to one request.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        raw, question = "Xupon, qual a nota dele?", "qual a nota dele?"
        await self.journal.create(
            "prior-owner",
            session_id="session",
            owner="owner",
            original_message="Fale de Minecraft",
            max_replans=3,
            turn_key="first",
        )
        await self.journal.create(
            "prior-neighbor",
            session_id="session",
            owner="neighbor",
            original_message="Confira meu evento",
            max_replans=3,
            turn_key="other",
        )
        model = ScriptedModel(
            (
                "context_resolver",
                resolved(
                    "Qual a nota do Minecraft?",
                    ids=["first"],
                    refs=[
                        {
                            "reference": "dele",
                            "value": "Minecraft",
                            "source": "conversation_history",
                            "source_id": "first",
                        },
                    ],
                    topic="Minecraft",
                ),
            ),
            ("understand_intent", intent("Obter a nota de Minecraft")),
            ("decide_policy", lookup("Minecraft", question)),
            ("evaluate_result", assessment(False, replan=True)),
            ("decide_policy", lookup("Minecraft avaliação crítica", question)),
            ("evaluate_result", assessment(True)),
        )
        self.search.side_effect = [{}, self.search.return_value]
        app = RequestOrchestrator(model, max_replans=1, journal=self.journal)
        history = [
            {"role": "user", "text": "Fale de Minecraft", "turn_id": "first"},
            {"role": "model", "text": "Minecraft é um jogo.", "turn_id": "first"},
            {"role": "user", "text": "Confira meu evento", "turn_id": "other"},
        ]
        reply = await self.collect(app, question, history=history, original_message=raw)
        self.assertEqual(reply[-1], "Critics scored the title 87.")
        self.assertEqual(self.search.await_count, 2)
        self.assertIn("Minecraft", self.search.await_args.args[0])
        self.assertNotIn("Confira meu evento", str(model.calls))
        self.assertEqual(self.events("input")[-1][1]["message"], raw)
        self.assertEqual(
            self.events("resolved_context")[0][1]["resolved_message"],
            "Qual a nota do Minecraft?",
        )
        request_id = self.events("input")[-1][0]
        self.assertEqual(
            self.events("replanning"),
            [(request_id, {"replan_count": 1, "max_replans": 1})],
        )
        self.assertEqual(
            self.events("executing"),
            [
                (request_id, {"replan_count": count, "max_replans": 1})
                for count in (0, 1)
            ],
        )
        with self.database.connect(readonly=True) as connection:
            self.assertEqual(
                [
                    tuple(row)
                    for row in connection.execute(
                        """SELECT stage,iteration FROM request_events WHERE request_id=?
                    AND stage IN ('structured_intent','policy','tool_result','evaluation','candidate','result') ORDER BY id""",
                        (request_id,),
                    )
                ],
                [
                    ("structured_intent", 1),
                    ("policy", 1),
                    ("tool_result", 1),
                    ("evaluation", 1),
                    ("policy", 2),
                    ("tool_result", 2),
                    ("candidate", 2),
                    ("evaluation", 2),
                    ("result", 2),
                ],
            )
        self.assertEqual(
            self.events("candidate"), [(request_id, {"message": reply[-1]})]
        )
        self.assertEqual(
            self.events("result"),
            [(request_id, {"type": "response", "message": reply[-1]})],
        )
        self.assertFalse(model.responses)

    async def test_waiting_request_resumes_under_same_id_after_restart(self):
        """Given a request waiting for a required detail,
        When the same speaker supplies it through a new orchestrator,
        Then the journal links both inputs and keeps the originally configured limit.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        first = RequestOrchestrator(
            ScriptedModel(
                ("understand_intent", intent("Consultar o horário")),
                ("decide_policy", policy("clarify", {"question": "De qual museu?"})),
            ),
            max_replans=0,
            journal=self.journal,
        )
        self.assertEqual(
            await self.collect(first, "Pesquise o horário do museu."),
            ["De qual museu?"],
        )
        await first.aclose()
        model = ScriptedModel(
            (
                "context_resolver",
                resolved("Pesquise o horário do Museu do Café.", resumes=True),
            ),
            ("understand_intent", intent("Consultar o horário do Museu do Café")),
            ("decide_policy", lookup("horário Museu do Café", "Museu do Café")),
            ("evaluate_result", assessment(True)),
        )
        second = RequestOrchestrator(model, max_replans=3, journal=self.journal)
        await self.collect(second, "Museu do Café", turn="2")
        first_id = self.events("input")[0][0]
        self.assertEqual(
            self.events("resumed_input"),
            [(first_id, {"message": "Museu do Café", "source": "stt"})],
        )
        self.assertEqual(model.calls[2][1]["remaining_replans"], 0)
        self.assertEqual(self.events("result")[0][0], first_id)

    async def test_each_replan_budget_limits_strategies_independently_of_writer(self):
        """Given searches that return no usable results and four budget settings,
        When the evaluator continually proposes an alternative strategy,
        Then 0 through 3 replans permit exactly 1 through 4 policy attempts.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        query = "Find the schedule."
        for limit in range(4):
            with self.subTest(limit=limit):
                sequence = [("understand_intent", intent("Find the schedule"))]
                for attempt in range(limit + 1):
                    sequence.extend(
                        (
                            (
                                "decide_policy",
                                lookup(f"schedule source {attempt}", query),
                            ),
                            ("evaluate_result", assessment(False, replan=True)),
                        )
                    )
                sequence.append(("evaluate_result", assessment(False, replan=True)))
                self.search.reset_mock()
                self.search.return_value = {}
                model = ScriptedModel(*sequence)
                app = RequestOrchestrator(
                    model, max_replans=limit, journal=self.journal
                )
                await self.collect(app, query, turn=str(limit + 1))
                self.assertEqual(self.search.await_count, limit + 1)
                self.assertFalse(model.responses)

    async def test_two_ordered_read_actions_fit_one_plan(self):
        """Given a request with two separately quoted lookups,
        When both reads are available and the replan budget is zero,
        Then both execute in sequence and the evaluated reply uses the combined result.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        first, second = "Look up Saturday hours", "look up Sunday hours"
        model = ScriptedModel(
            ("understand_intent", intent("Check weekend hours", "mixed")),
            (
                "decide_policy",
                policy(
                    "execute_tool",
                    {
                        "tool": "consultar_web",
                        "arguments": {"consulta": "Hours Saturday"},
                        "source_quote": first,
                    },
                    remaining=[
                        {
                            "decision": "execute_tool",
                            "action": {
                                "tool": "consultar_web",
                                "arguments": {"consulta": "Hours Sunday"},
                                "source_quote": second,
                            },
                        }
                    ],
                ),
            ),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, max_replans=0, journal=self.journal)
        await self.collect(app, f"{first} and {second}.")
        self.assertEqual(
            [call.args[0] for call in self.search.await_args_list],
            ["Hours Saturday", "Hours Sunday"],
        )
        self.assertEqual(len(self.events("policy")), 1)
        self.assertFalse(model.responses)

    async def test_temporarily_failed_read_gets_one_technical_retry(self):
        """Given a read that times out once before returning usable evidence,
        When replanning is disabled,
        Then the original plan may retry that read once and expose both observations.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        query = "Search for opening hours."
        self.search.side_effect = [
            TimeoutError("synthetic transient failure"),
            self.search.return_value,
        ]
        model = ScriptedModel(
            ("understand_intent", intent("Check hours")),
            ("decide_policy", lookup("opening hours", query)),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, max_replans=0, journal=self.journal)
        await self.collect(app, query)
        self.assertEqual(self.search.await_count, 2)
        self.assertEqual(len(self.events("policy")), 1)
        with self.database.connect(readonly=True) as connection:
            retries = [
                row["retry_count"]
                for row in connection.execute(
                    "SELECT retry_count FROM request_events WHERE stage='tool_result' ORDER BY id"
                )
            ]
        self.assertEqual(retries, [0, 1])

    async def test_reset_prefix_runs_the_suffix_in_a_fresh_scope(self):
        """Given a matching former transcript and a compound explicit reset,
        When the suffix requests a public lookup,
        Then it belongs to the same logical request in the new session without prior history.

        Source: docs/engineering/intent-routing.md#replay-protection
        """
        prior = "private prior topic"
        await self.journal.create(
            "before",
            session_id="session",
            owner="owner",
            original_message=prior,
            max_replans=0,
            turn_key="prior",
        )
        suffix = "find museum hours"
        utterance = f"Start over and {suffix}."
        model = ScriptedModel(
            ("understand_intent", intent("Check museum hours")),
            ("decide_policy", lookup("museum hours", suffix)),
            ("evaluate_result", assessment(True)),
        )
        app = RequestOrchestrator(model, max_replans=0, journal=self.journal)
        result = await self.collect(
            app,
            utterance,
            history=[
                {"role": "user", "text": prior, "turn_id": "prior"},
            ],
        )
        self.assertEqual(result[0]["event"], "routed_reset")
        self.assertNotIn(prior, str(model.calls))
        self.assertEqual(model.calls[0][1]["original_message"], utterance)
        self.assertEqual(
            self.events("context_reset")[0][0], self.events("result")[0][0]
        )
        self.search.assert_awaited_once()

    async def test_rejected_candidate_is_never_published_during_evaluation(self):
        """Given a candidate answer and an evaluator waiting for evidence,
        When the evaluation rejects the candidate,
        Then its text never reaches either voice pipeline.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        entered, release = asyncio.Event(), asyncio.Event()

        class SlowModel(ScriptedModel):
            async def complete_structured(self, operation, system, payload, schema):
                """Pause the evaluation to test publication ordering."""
                if operation == "evaluate_result":
                    entered.set()
                    await release.wait()
                return await super().complete_structured(
                    operation, system, payload, schema
                )

        app = RequestOrchestrator(
            SlowModel(
                ("understand_intent", intent("Explain the topic", "explanation")),
                ("decide_policy", policy("respond", {"focus": ""})),
                ("evaluate_result", assessment(False)),
                ("evaluate_result", assessment(False)),
            ),
            max_replans=0,
            journal=self.journal,
        )
        task = asyncio.create_task(self.collect(app, "Explain the topic"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertFalse(task.done())
            self.assertEqual(self.events("result"), [])
        finally:
            release.set()
        result = await task
        self.assertNotIn("Critics scored", str(result))
        self.assertEqual(len(self.events("result")), 1)

    async def test_evaluator_cannot_claim_completed_lookup_without_evidence(self):
        """Given a search with an empty result and an overconfident evaluator,
        When the request evaluates an invented score,
        Then deterministic evidence checks keep the candidate out of the reply.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        question = "Search for the score."
        self.search.return_value = {}
        app = RequestOrchestrator(
            ScriptedModel(
                ("understand_intent", intent("Look up the score")),
                ("decide_policy", lookup("rating", question)),
                ("evaluate_result", assessment(True)),
                ("evaluate_result", assessment(True)),
            ),
            max_replans=0,
            journal=self.journal,
        )
        outcome = await self.collect(app, question)
        self.assertNotIn("Critics scored", str(outcome))
        self.assertEqual(
            self.events("evaluation")[-1][1]["reason"], "missing_tool_evidence"
        )

    def test_resolver_rejects_fabricated_provenance_and_changed_numbers(self):
        """Given a bounded history projection and a protected numeral,
        When a resolver invents an origin or changes the requested number,
        Then the rewrite is rejected before understanding.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        history = [
            {"role": "user", "text": str(i), "turn_id": str(i)} for i in range(30)
        ]
        pairs = history_pairs(history, {str(i): "owner" for i in range(30)}, "owner")
        self.assertEqual(len(pairs), 25)
        self.assertEqual(pairs[0]["id"], "5")
        with self.assertRaises(RequestError):
            parse_context(
                resolved("Read 8 entries"),
                Input("Read 3 entries", "Read 3 entries"),
                pairs,
                "",
                None,
            )
        with self.assertRaises(RequestError):
            parse_context(
                resolved("What is its schedule?", ids=["4"]),
                Input("What is its schedule?", "What is its schedule?"),
                pairs,
                "",
                None,
            )
        with self.assertRaises(RequestError):
            parse_context(
                resolved("Create an appointment"),
                Input("What is the weather?", "What is the weather?"),
                pairs,
                "",
                None,
            )
