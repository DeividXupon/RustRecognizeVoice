"""Verify calendar effect scope and private grants on the installed request flow."""

import json
import unittest
from unittest.mock import patch

from tests.backend.routing.integration import test_request_authorization as fixture
from tests.support.people import TEST_SECRET
from tests.support.request_steps import ScriptedModel, intent, policy, resolved
from xupon.conversation.requests.contracts import RequestError
from xupon.conversation.requests.effect_grounding import validate_effect
from xupon.conversation.tools import ToolCall
from xupon.features.people.registration import Interview

_DATE = "2030-12-25"
_OWNER = {"phase": "known", "speaker_id": "Deivid-Souza"}
_LUNCH = {"acao": "criar", "data": _DATE, "titulo": "Almoço", "hora": "12:00"}


class RequestEffectFencingTests(unittest.IsolatedAsyncioTestCase):
    """Use installed SQLite effects, rather than trusting spoken receipts."""

    setUp = fixture.RequestAuthorizationTests.setUp
    turn = fixture.RequestAuthorizationTests.turn
    events = fixture.RequestAuthorizationTests.events

    async def test_keyboard_date_reply_uses_original_calendar_authorization(self):
        """Given a calendar request waiting for a date and an unrecognized keyboard user,
        When the model gives the date as the action's source and then corrects its quote,
        Then the same request reaches identity verification with its exact appointment.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        original = "Marque Almoço na minha agenda às 12 horas."
        reply = "Para o dia 25 de dezembro de 2030."

        def proposal(quote):
            """Keep the appointment fixed while changing only its claimed authorization."""
            return policy(
                "execute_tool",
                {"tool": "calendario", "arguments": _LUNCH, "source_quote": quote},
            )

        model = ScriptedModel(
            ("understand_intent", intent("Agendar almoço", "action")),
            ("decide_policy", policy("clarify", {"question": "Para qual data?"})),
            ("context_resolver", resolved(reply, ids=["ineligible"], resumes=True)),
            ("context_resolver", resolved(reply)),
            ("understand_intent", intent("Agendar almoço no dia indicado", "action")),
            ("decide_policy", proposal(reply)),
            ("decide_policy", proposal(original)),
        )
        self.app.coordinator.semantics.model = model
        for turn, text in enumerate((original, reply), start=1):
            _ = [
                item
                async for item in self.app.stream(
                    text, conversation_id=self.session, turn_id=turn, source="text"
                )
            ]
        self.assertFalse(model.responses)
        self.assertIn("initial request", model.calls[-1][1]["validation_feedback"])
        self.assertEqual(self.events(), [])
        with self.database.connect(readonly=True) as conn:
            rows = conn.execute("SELECT status FROM requests").fetchall()
            self.assertEqual([row[0] for row in rows], ["awaiting_user"])
            results = conn.execute(
                "SELECT outcome FROM request_events WHERE stage='tool_result'"
            ).fetchall()
            self.assertEqual([row[0] for row in results], ["clarify"])

    def test_calendar_proposal_cannot_change_the_date_supplied_in_clarification(self):
        """Given an explicit calendar request followed by a complete date,
        When the model quotes the initial authorization but proposes a different date,
        Then the local effect check rejects the proposal before execution.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        original = "Marque Almoço na minha agenda às 12 horas."
        reply = "Para o dia 25 de dezembro de 2030."
        call = ToolCall("calendario", {**_LUNCH, "data": "2031-12-25"})
        with self.assertRaisesRegex(RequestError, "date supplied"):
            validate_effect(call, original, original, reply, reply)

    async def test_private_grant_is_consumed_before_the_next_operation(self):
        """Given two independent calendar commands from an unrecognized speaker,
        When the private workflow verifies only the first command,
        Then the second command waits for its own author authorization.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        dinner = f"crie Jantar em {_DATE}."
        lunch = f"Crie Almoço em {_DATE} às 12:00"
        original = self.model.complete_structured

        async def propose(operation, system, payload, schema):
            result = await original(operation, system, payload, schema)
            if operation == "decide_policy":
                result["remaining_actions"] = [
                    {
                        "decision": "execute_tool",
                        "action": {
                            "tool": "calendario",
                            "source_quote": dinner,
                            "arguments": {
                                "acao": "criar",
                                "data": _DATE,
                                "titulo": "Jantar",
                            },
                        },
                    }
                ]
            return result

        with patch.object(self.model, "complete_structured", propose):
            first = await self.turn(
                1, f"{lunch} e {dinner}", arguments=_LUNCH, quote=lunch
            )
            second = await self.turn(
                2, "Sou Jessica.", history=[{"role": "model", "text": first[-1]}]
            )
            challenge = next(
                item
                for item in second
                if isinstance(item, dict) and item.get("event") == "secret_required"
            )
            interview = Interview(self.store)
            interview.challenge_for(
                challenge["profile_id"], challenge["call"], challenge["session"]
            )
            verified = {}
            self.assertIsNone(interview.answer(TEST_SECRET, verified, self.session))
            await self.turn(3, "Pedido autorizado.", speaker=verified)
        self.assertEqual(self.events(), [("Almoço", "jessica")])
        with self.database.connect(readonly=True) as conn:
            self.assertEqual(
                [row[0] for row in conn.execute("SELECT status FROM requests")],
                ["awaiting_user"],
            )

    async def test_committed_scope_cannot_be_replanned_with_different_arguments(self):
        """Given a committed order and an evaluator incorrectly requesting another plan,
        When the model changes the description and crops the same authorized wording,
        Then the journal records the rejected result in the second attempt and the calendar changes once.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.app.coordinator.max_replans = 1
        original = self.model.complete_structured

        async def propose(operation, system, payload, schema):
            result = await original(operation, system, payload, schema)
            if operation == "decide_policy":
                result["remaining_actions"] = [
                    {"decision": "respond", "action": {"focus": "Summarize the edit"}}
                ]
                if self.model.operations.count(operation) > 1:
                    result["action"]["arguments"] = {
                        **_LUNCH,
                        "descricao": "Confirmado",
                    }
                    result["action"]["source_quote"] = "agende Almoço"
            if operation == "evaluate_result":
                result.update(
                    can_replan=True, decision="replan", feedback="Try another strategy"
                )
            return result

        with patch.object(self.model, "complete_structured", propose):
            await self.turn(
                1,
                f"Por favor, agende Almoço em {_DATE} às 12:00.",
                arguments=_LUNCH,
                speaker=_OWNER,
            )
        self.assertEqual(self.model.operations.count("decide_policy"), 2)
        self.assertEqual(self.events(), [("Almoço", "deivid")])
        with self.database.connect(readonly=True) as conn:
            self.assertEqual(
                [
                    row[0]
                    for row in conn.execute(
                        "SELECT outcome FROM request_events WHERE stage='effect_claim'"
                    )
                ],
                ["committed"],
            )
            blocked = conn.execute(
                """SELECT iteration,retry_count,payload FROM request_events
                WHERE stage='tool_result' AND outcome='failed'"""
            ).fetchone()
            self.assertIsNotNone(blocked)
            assert blocked is not None
            self.assertEqual((blocked["iteration"], blocked["retry_count"]), (2, None))
            self.assertEqual(
                json.loads(blocked["payload"])["result"]["error_code"],
                "duplicate_effect",
            )

    async def test_explicit_calendar_time_and_date_cannot_be_changed_by_policy(self):
        """Given a direct request specifying a calendar date and time,
        When the model proposes a different date or time,
        Then neither proposal reaches the calendar.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        cases = (
            (f"Agende Almoço em {_DATE} às 12:00.", {"hora": "13:00"}),
            (f"Agende Almoço em {_DATE} às 12:00.", {"data": "2030-12-26"}),
            ("Agende Almoço em 25/12/2030.", {"data": "2031-12-25"}),
            (
                "Schedule lunch for December 25 at 1:30 pm.",
                {"titulo": "Lunch", "hora": "01:30"},
            ),
        )
        for number, (text, changes) in enumerate(cases, 1):
            with self.subTest(text=text, changes=changes):
                await self.turn(
                    number,
                    text,
                    arguments={**_LUNCH, **changes},
                    speaker=_OWNER,
                )
        self.assertEqual(self.events(), [])
