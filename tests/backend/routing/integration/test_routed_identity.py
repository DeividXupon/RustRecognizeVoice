"""Verify that private continuations and reference windows respect speaker boundaries."""

from tests.support.people import PeopleWorkflowFixture, TEST_SECRET
from tests.support.router import RecordedRouter
from xupon.conversation.routing.coordinator import RouteCoordinator
from xupon.conversation.routing.replies import RoutedAnswers
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.registration import Interview


class Writer:
    async def write(self, text, history, evidence=None):
        yield "answer"


class RoutedIdentityTests(PeopleWorkflowFixture):
    def setUp(self):
        super().setUp()
        self.router = RecordedRouter()
        self.app = RoutedAnswers(
            RouteCoordinator(self.router),
            Writer(),
            ToolServices(calendar=self.calendar),
            self.people,
        )

    async def turn(self, text, id, *, speaker=None, history=()):
        return [
            item
            async for item in self.app.stream(
                text, history, conversation_id=self.session, turn_id=id, speaker=speaker
            )
        ]

    async def test_private_calendar_slot_completion_and_authorized_resume_never_send_secret_to_router(
        self,
    ) -> None:
        """Given a routed operation with private speaker context,
        When a calendar argument is supplied and authorization resumes,
        Then the passphrase is never sent to the router.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        create = "crie almoço de natal"
        self.router.decisions.append([("tools.calendar", create)])
        self.router.calls.append(ToolCall("calendario", self.args))
        out = await self.turn(create, 1)
        prompt = out[-1]
        self.assertFalse(self.calendar.store.path.exists())
        self.router.decisions.append([("needs_context", "Sou Jessica")])
        reply = await self.turn(
            "Sou Jessica", 2, history=[{"role": "model", "text": prompt}]
        )
        challenge = next(
            e for e in reply if isinstance(e, dict) and e["event"] == "secret_required"
        )
        interview = Interview(self.store)
        interview.challenge_for(
            challenge["profile_id"], challenge["call"], challenge["session"]
        )
        verified = {}
        self.assertIsNone(interview.answer(TEST_SECRET, verified, self.session))
        before = list(self.router.inputs)
        records = await self.turn("pedido autorizado", 3, speaker=verified)
        self.assertEqual(before, self.router.inputs)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(
            any(isinstance(e, dict) and e.get("phase") == "done" for e in records)
        )
        self.assertNotIn(TEST_SECRET, str(self.router.inputs))
        self.assertEqual(
            [c for _, c in self.router.inputs],
            [
                (),
                (
                    {
                        "path": "tools.people",
                        "outcome": "pending",
                        "missing": "speaker identity",
                    },
                ),
            ],
        )

    async def test_new_speaker_never_receives_another_speakers_calendar_reference(
        self,
    ) -> None:
        """Given a routed operation with private speaker context,
        When a different speaker refers to a calendar entry,
        Then the previous speaker's private reference is withheld.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        create = "crie almoço de natal"
        self.router.decisions.append([("tools.calendar", create)])
        self.router.calls.append(ToolCall("calendario", self.args))
        await self.turn(
            create, 1, speaker={"phase": "known", "speaker_id": "Deivid-Souza"}
        )
        self.router.decisions.append([("needs_context", "e ele?")])
        await self.turn(
            "e ele?", 2, speaker={"phase": "unknown", "speaker_id": "other"}
        )
        self.assertEqual(self.router.inputs[-1][1], ())
        self.assertEqual(len(self.router.inputs), 2)
        self.router.decisions.extend(
            [
                [("needs_context", "e o horário?")],
                [("conversation.answer", "e o horário?")],
            ]
        )
        await self.turn(
            "e o horário?", 3, speaker={"phase": "known", "speaker_id": "Deivid-Souza"}
        )
        context = self.router.inputs[-1][1]
        self.assertEqual(context[0]["path"], "tools.calendar")
        self.assertEqual(context[0]["event"]["title"], self.args["titulo"])
        self.assertNotIn("topic", str(context))

    async def test_secret_restores_only_the_verified_call_then_rechecks_the_next_action(
        self,
    ) -> None:
        """Given a routed operation with private speaker context,
        When a passphrase authorizes one sealed call,
        Then only that call resumes and the following action is checked again.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        first, second = "create lunch", "open Jessica's notification settings"
        self.router.decisions.append(
            [("tools.calendar", first), ("tools.notifications", second)]
        )
        self.router.calls.extend(
            [
                ToolCall("calendario", self.args),
                ToolCall(
                    "notificacoes_da_figura",
                    {"acao": "mostrar_configuracao", "nome": "Jessica"},
                ),
            ]
        )
        opening = await self.turn(first + " and " + second, 1)
        self.router.decisions.append([("needs_context", "I am Jessica")])
        identity = await self.turn(
            "I am Jessica", 2, history=[{"role": "model", "text": opening[-1]}]
        )

        def challenge(items):
            return next(
                i
                for i in items
                if isinstance(i, dict) and i.get("event") == "secret_required"
            )

        def verify(event):
            interview = Interview(self.store)
            interview.challenge_for(
                event["profile_id"], event["call"], event["session"]
            )
            speaker = {}
            self.assertIsNone(interview.answer(TEST_SECRET, speaker, self.session))
            return speaker

        one = challenge(identity)
        self.assertEqual(one["call"]["name"], "calendario")
        self.assertFalse(self.calendar.store.path.exists())
        verified = await self.turn("request authorized", 3, speaker=verify(one))
        two = challenge(verified)
        self.assertTrue(
            any(
                isinstance(i, dict)
                and i.get("event") == "calendar"
                and i.get("phase") == "done"
                for i in verified
            )
        )
        self.assertEqual(two["call"]["name"], "notificacoes_da_figura")
        self.assertNotEqual(
            one["call"]["routing_continuation"], two["call"]["routing_continuation"]
        )
        complete = await self.turn("request authorized", 4, speaker=verify(two))
        self.assertTrue(
            any(
                isinstance(i, dict)
                and i.get("event") == "ntfy"
                and i.get("phase") == "done"
                for i in complete
            )
        )
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.router.selections), 2)
        self.assertNotIn(TEST_SECRET, str(self.router.inputs))

    async def test_registration_in_a_compound_prompts_before_any_calendar_write(
        self,
    ) -> None:
        """Given a routed operation with private speaker context,
        When registration is requested together with calendar creation,
        Then the interview prompts before any calendar write.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        self.router.decisions.append(
            [("tools.calendar", "create lunch"), ("tools.people", "register me")]
        )
        self.router.calls.extend(
            [ToolCall("calendario", self.args), ToolCall("start_registration", {})]
        )
        result = await self.turn(
            "create lunch and register me",
            1,
            speaker={"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertEqual(len(result), 1)
        self.assertIsInstance(result[0], str)
        self.assertFalse(self.calendar.store.path.exists())
        self.assertIsNone(self.app.coordinator.state.pending)
