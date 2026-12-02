"""Verify calendar effect scope and private grants on the installed request flow."""

import unittest
from unittest.mock import patch

from tests.backend.routing.integration import test_request_authorization as fixture
from tests.support.people import TEST_SECRET
from xupon.features.people.registration import Interview

_DATE = "2030-12-25"
_OWNER = {"phase": "known", "speaker_id": "Deivid-Souza"}
_LUNCH = {"acao": "criar", "data": _DATE, "titulo": "Almoço", "hora": "12:00"}


class RequestEffectFencingTests(unittest.IsolatedAsyncioTestCase):
    """Use installed SQLite effects, rather than trusting spoken receipts."""

    setUp = fixture.RequestAuthorizationTests.setUp
    turn = fixture.RequestAuthorizationTests.turn
    events = fixture.RequestAuthorizationTests.events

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
        Then the journal rejects a second dispatch of the same requested operation.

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
