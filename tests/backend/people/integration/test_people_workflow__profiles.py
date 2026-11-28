"""Behavior tests for people workflow."""

import asyncio
from tests.support.people import PeopleWorkflowFixture
from tests.support.tool_stream import connection, event
from xupon.features.people.profiles import PeopleStore, new_topic
from xupon.features.people.registration import Interview
from xupon.features.people.workflow import AUTHOR_FUNCTION, PeopleWorkflow


class PeopleTests(PeopleWorkflowFixture):
    async def test_claimed_name_requires_secret_before_any_calendar_write(self) -> None:
        """Given a household with registered and unidentified speakers,
        When a person claims a name before creating an event,
        Then a secret is required before writing to the calendar.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L12-L27
        """
        await self.route("calendario", self.args, "Crie um almoço")
        call = {"functionCall": {"name": AUTHOR_FUNCTION, "args": {"nome": "Jessica"}}}
        async with connection([event([call])], None) as (api, _, _):
            api.people, api.calendar = self.people, self.calendar
            result = [
                x async for x in api.stream("Sou Jessica", conversation_id=self.session)
            ]
        challenge = next(
            x for x in result if isinstance(x, dict) and x["event"] == "secret_required"
        )
        self.assertFalse(self.calendar.store.path.exists())
        self.assertNotIn("calendar_request", self.store.session(self.session))
        interview = Interview(self.store)
        interview.challenge_for(
            challenge["profile_id"], challenge["call"], challenge["session"]
        )
        speaker = {}
        self.assertIn(
            "bloqueado", interview.answer("outra frase", speaker, self.session)
        )
        self.assertEqual(speaker, {})
        self.assertEqual(self.sent, [])
        self.assertFalse(self.calendar.store.path.exists())

    async def test_unknown_voice_defers_creation_then_rejects_new_name_without_registering(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When an unknown voice supplies a new name,
        Then creation is deferred and the unknown name cannot register a person.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L29-L37
        """
        output, _ = await self.route("calendario", self.args, "Crie um almoço")
        self.assertEqual(self.text(output), "Quem está criando esse evento?")
        self.assertFalse(self.calendar.store.path.exists())
        output, _ = await self.route(AUTHOR_FUNCTION, {"nome": "Carlos"}, "Sou Carlos")
        self.assertIn("Cadastre essa pessoa", self.text(output))
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(
            [p["name"] for p in self.store.profiles()], ["Deivid", "Jessica"]
        )
        self.assertEqual(self.sent, [])

    async def test_manual_author_resumes_original_request_and_schedules_exactly_one_test(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When a calendar author is supplied manually,
        Then the original request resumes and exactly one test notification is scheduled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L39-L57
        """
        await self.route("calendario", self.args, "Crie um almoço")
        # Pending work and identity must survive service recreation.
        self.people = PeopleWorkflow(
            PeopleStore(self.store.directory, clock=lambda: self.clock[0]),
            self.notifications,
        )
        output, _ = await self.route(
            AUTHOR_FUNCTION, {"nome": "Jessica"}, "Eu sou a Jéssica"
        )
        self.assertIn("Anotei “Almoço”", self.text(output))
        self.assertIn(
            self.store.get("jessica")["notifications"]["topic"], self.text(output)
        )
        self.assertIn(
            "xis, u, pê, ó, ene, hífen, jota, é, esse, esse, i, cê, á, hífen",
            self.text(output),
        )
        self.assertIn("dez minutos", self.text(output))
        panels = [x for x in output if isinstance(x, dict) and x.get("event") == "ntfy"]
        self.assertEqual(panels, [])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(int(self.sent[0].headers["At"]), 2600)
        self.assertNotIn("Almoço", self.sent[0].content.decode())
        self.assertNotIn("status", self.store.get("jessica")["notifications"])
        self.assertEqual(self.store.get("jessica")["speaker_ids"], [])
        data = await self.calendar.execute({"acao": "consultar", "data": "2030-12-25"})
        self.assertEqual(data["events"][0]["author_name"], "Jessica")
        self.assertNotIn("calendar_request", self.store.session(self.session))

    async def test_known_speaker_uses_profile_without_asking_and_preserves_markdown_context(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the speaker matches a known profile,
        Then the profile is used directly and its Markdown context survives.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L59-L66
        """
        path = self.store.directory / "deivid.md"
        path.write_text(path.read_text() + "Prefere respostas curtas.\n")
        output, requests = await self.route(
            "calendario",
            self.args,
            "Crie um almoço",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertNotIn("Quem está criando", self.text(output))
        self.assertIn("Prefere respostas curtas", str(requests[0]["systemInstruction"]))
        self.assertIn("Prefere respostas curtas", path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    async def test_anonymous_or_old_voice_never_selects_profile(self) -> None:
        """Given a household with registered and unidentified speakers,
        When an anonymous or old voice result arrives,
        Then it cannot select a profile.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L68-L73
        """
        for speaker in (
            {"phase": "unknown", "speaker_id": "Deivid-Souza"},
            {"phase": "known", "speaker_id": "speaker_0"},
            {"phase": "error", "speaker_id": ""},
        ):
            output, _ = await self.route(
                "calendario", self.args, "Crie evento", speaker
            )
            self.assertIn("Quem está criando", self.text(output))
        self.assertFalse(self.calendar.store.path.exists())

    async def test_event_title_or_negated_identity_cannot_claim_pending_creation(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When a title or negated identity contains a person's name,
        Then it cannot claim the pending creation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L75-L81
        """
        await self.route("calendario", self.args, "Crie almoço")
        for question in ("Crie o aniversário da Jessica", "Não sou Jessica"):
            output, _ = await self.route(AUTHOR_FUNCTION, {"nome": "Jessica"}, question)
            self.assertIn("nome de quem está criando", self.text(output))
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent, [])

    async def test_similar_transcription_asks_before_creating_and_explicit_yes_resumes(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When a name sounds like a registered person,
        Then the workflow asks before creation and explicit confirmation resumes it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L83-L98
        """
        await self.route("calendario", self.args, "Crie almoço")
        # The transcript takes precedence over a name corrected by Gemini.
        output, _ = await self.route(
            AUTHOR_FUNCTION, {"nome": "Deivid"}, "Meu nome é David."
        )
        self.assertEqual(self.text(output), "Você se refere a Deivid?")
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent, [])
        self.people = PeopleWorkflow(
            PeopleStore(self.store.directory, clock=lambda: self.clock[0]),
            self.notifications,
        )
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Deivid"},
            "Sim.",
            history=[{"role": "model", "text": "Você se refere a Deivid?"}],
        )
        self.assertIn("Anotei", self.text(output))
        self.assertIn(
            self.store.get("deivid")["notifications"]["topic"], self.text(output)
        )
        data = await self.calendar.execute({"acao": "consultar", "data": "2030-12-25"})
        self.assertEqual(data["events"][0]["author_name"], "Deivid")
        self.assertNotIn("author_suggestion", self.store.session(self.session))
        self.assertIsNone(self.store.by_name("David"))

    async def test_no_or_unrelated_yes_cannot_accept_similar_name(self) -> None:
        """Given a household with registered and unidentified speakers,
        When a person declines or gives an unrelated yes,
        Then the suggested identity is not accepted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L100-L112
        """
        await self.route("calendario", self.args, "Crie almoço")
        output, _ = await self.route(AUTHOR_FUNCTION, {"nome": "David"}, "Sou David")
        self.assertEqual(self.text(output), "Você se refere a Deivid?")
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Deivid"},
            "Não.",
            history=[{"role": "model", "text": "Você se refere a Deivid?"}],
        )
        self.assertIn("nome de quem está criando", self.text(output))
        self.assertNotIn("author_suggestion", self.store.session(self.session))
        await self.route(AUTHOR_FUNCTION, {"nome": "David"}, "David")
        await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Deivid"},
            "Sim",
            history=[{"role": "model", "text": "Quer conversar sobre outra coisa?"}],
        )
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent, [])

    async def test_similar_names_with_multiple_candidates_never_pick_a_person(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When several people have similar names,
        Then the workflow does not pick one automatically.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L114-L125
        """
        with self.store.lock():
            self.store.write_profile(
                dict(
                    version=2,
                    id="davide",
                    name="Davide",
                    speaker_ids=[],
                    notifications=dict(topic=new_topic("davide")),
                ),
                "# Davide\n\n## Contexto\n",
            )
        await self.route("calendario", self.args, "Crie almoço")
        output, _ = await self.route(AUTHOR_FUNCTION, {"nome": "David"}, "Sou David")
        self.assertIn("Deivid", self.text(output))
        self.assertIn("Davide", self.text(output))
        self.assertIn("Qual deles", self.text(output))
        self.assertNotIn("author_suggestion", self.store.session(self.session))
        self.assertFalse(self.calendar.store.path.exists())

    async def test_late_current_speaker_result_is_used_but_new_session_does_not_inherit_pending(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When identity arrives late for the current turn or after a session change,
        Then only the current turn can use it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L127-L146
        """
        speaker = {"phase": "identifying", "speaker_id": ""}

        async def finish():
            await asyncio.sleep(0.05)
            speaker.update(phase="known", speaker_id="Deivid-Souza")

        task = asyncio.create_task(finish())
        turn = await self.people.turn(self.session, speaker, "Pedido", [])
        await task
        self.assertEqual(turn.actor["id"], "deivid")
        late = {"phase": "unknown", "speaker_id": ""}
        turn = await self.people.turn(self.session, late, "Pedido", [])
        late.update(phase="known", speaker_id="Deivid-Souza")
        author, reply = turn.guard_calendar(self.args)
        self.assertEqual(author["id"], "deivid")
        self.assertEqual(reply, "")
        await self.route("calendario", self.args, "Crie almoço")
        self.session = "b" * 32
        output, _ = await self.route(AUTHOR_FUNCTION, {"nome": "Deivid"}, "Sou Deivid")
        self.assertIn("Não há uma criação", self.text(output))
        self.assertFalse(self.calendar.store.path.exists())
