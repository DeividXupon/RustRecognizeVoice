"""Behavior tests for people workflow."""

from tests.support.people import PeopleWorkflowFixture
from xupon.features.calendar.service import CalendarError, validate_arguments
from xupon.features.people.workflow import AUTHOR_FUNCTION


class PeopleTests(PeopleWorkflowFixture):
    async def test_unknown_removal_waits_for_identity_and_similar_name_confirmation(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When an unknown speaker requests deletion with a similar name,
        Then deletion waits for identification and confirmation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L148-L166
        """
        await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        remove = {
            "acao": "remover",
            "data": self.args["data"],
            "titulo": self.args["titulo"],
        }
        output, _ = await self.route("calendario", remove, "Apague o almoço")
        self.assertEqual(self.text(output), "Quem está solicitando a remoção?")
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Carlos"},
            "Sou Carlos",
            history=[{"role": "model", "text": self.text(output)}],
        )
        self.assertIn("Cadastre essa pessoa", self.text(output))
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "David"},
            "David",
            history=[{"role": "model", "text": self.text(output)}],
        )
        self.assertEqual(self.text(output), "Você se refere a Deivid?")
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Deivid"},
            "Sim",
            history=[{"role": "model", "text": "Você se refere a Deivid?"}],
        )
        self.assertIn("Removi", self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 0)
        self.assertNotIn("calendar_request", self.store.session(self.session))
        self.assertEqual(self.sent, [])

    async def test_spelled_and_repeated_name_resumes_removal_without_asking_again(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the requester spells and repeats their name,
        Then the original deletion resumes without repeating the question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L168-L178
        """
        for question in (
            "É o D-E-I-V-I-D, Deivid.",
            "D E I V I D",
            "Sou Deivid, Deivid.",
            "Sim, sou o Deivid.",
        ):
            with self.subTest(question=question):
                await self.calendar.execute(
                    self.args, author={"id": "deivid", "name": "Deivid"}
                )
                await self.route(
                    "calendario",
                    {"acao": "remover", "data": self.args["data"]},
                    "Apague o almoço",
                )
                output, _ = await self.route(
                    AUTHOR_FUNCTION,
                    {"nome": "Deivid"},
                    question,
                    history=[
                        {"role": "model", "text": "Quem está solicitando a remoção?"}
                    ],
                )
                self.assertIn("Removi", self.text(output))
                self.assertNotIn("Quem está solicitando", self.text(output))
                self.assertEqual(self.calendar.store.routing_snapshot()["total"], 0)
        self.assertEqual(self.sent, [])

    async def test_natural_self_introduction_with_david_confirms_deivid_then_finishes_removal(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When a self-introduction sounds like a registered name,
        Then confirmation resolves the match before deletion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L180-L200
        """
        await self.calendar.execute(
            dict(self.args, titulo="Evento da Jessica"),
            author={"id": "jessica", "name": "Jessica"},
        )
        for question in (
            "Eu, o David.",
            "Eu o David",
            "Eu, David.",
            "Eu, sou o David.",
            "Sou eu, o David.",
            "Me chamo David.",
            "É, o David.",
            "Meu nome é, David.",
        ):
            with self.subTest(question=question):
                created = await self.calendar.execute(
                    self.args, author={"id": "deivid", "name": "Deivid"}
                )
                await self.route(
                    "calendario",
                    {
                        "acao": "remover",
                        "data": self.args["data"],
                        "id": created["event_id"],
                    },
                    "Remova meu almoço",
                )
                output, requests = await self.route(
                    AUTHOR_FUNCTION,
                    {"nome": "Deivid"},
                    question,
                    history=[
                        {"role": "model", "text": "Quem está solicitando a remoção?"}
                    ],
                )
                self.assertEqual(self.text(output), "Você se refere a Deivid?")
                self.assertEqual(requests, [])
                self.assertEqual(self.calendar.store.routing_snapshot()["total"], 2)
                confirmation = (
                    "Sim, eu sou o David." if question.startswith("Eu") else "Sim."
                )
                output, requests = await self.route(
                    AUTHOR_FUNCTION,
                    {"nome": "David"},
                    confirmation,
                    history=[{"role": "model", "text": "Você se refere a Deivid?"}],
                )
                self.assertEqual(requests, [])
                self.assertIn("Removi “Almoço”", self.text(output))
                remaining = self.calendar.store.routing_snapshot()["events"]
                self.assertEqual(len(remaining), 1)
                self.assertEqual(remaining[0]["author_id"], "jessica")
        self.assertEqual(self.sent, [])

    async def test_spelling_in_an_event_or_conflicting_names_does_not_identify_requester(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the utterance spells an event name or contains conflicting names,
        Then it cannot identify the requester.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L202-L210
        """
        await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        for question in (
            "Remova o evento do D-E-I-V-I-D, Deivid.",
            "É o D-E-I-V-I-D, Jessica.",
            "Não sou o D-E-I-V-I-D, Deivid.",
        ):
            await self.route(
                "calendario",
                {"acao": "remover", "data": self.args["data"]},
                "Apague o almoço",
            )
            output, _ = await self.route(
                AUTHOR_FUNCTION,
                {"nome": "Deivid"},
                question,
                history=[{"role": "model", "text": "Quem está solicitando a remoção?"}],
            )
            self.assertNotIn("Removi", self.text(output))
            self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)

    async def test_model_asking_identity_before_saving_request_does_not_cause_second_question(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the model asks for identity before saving the pending call,
        Then the system avoids a second identity question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L212-L218
        """
        await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        output, _ = await self.route(
            "calendario",
            {"acao": "remover", "data": self.args["data"]},
            "É o D-E-I-V-I-D, Deivid.",
            history=[
                {"role": "user", "text": "Apague o almoço"},
                {"role": "model", "text": "Quem está falando?"},
            ],
        )
        self.assertIn("Removi", self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 0)

    async def test_model_repeating_calendar_call_cannot_change_target_of_identity_confirmation(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the model repeats a pending calendar call,
        Then the target of the identity challenge cannot be changed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L220-L228
        """
        first = await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        second = await self.calendar.execute(
            dict(self.args, titulo="Outro"), author={"id": "deivid", "name": "Deivid"}
        )
        await self.route(
            "calendario",
            {"acao": "remover", "data": self.args["data"], "id": first["event_id"]},
            "Apague o almoço",
        )
        output, _ = await self.route(
            "calendario",
            {"acao": "remover_todos", "escopo": "agenda"},
            "É o D-E-I-V-I-D, Deivid.",
            history=[{"role": "model", "text": "Quem está solicitando a remoção?"}],
        )
        self.assertIn("Removi “Almoço”", self.text(output))
        self.assertEqual(
            [e["id"] for e in self.calendar.store.routing_snapshot()["events"]],
            [second["event_id"]],
        )

    async def test_identity_after_topic_change_does_not_resume_an_old_deletion(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the user changes topics before supplying identity,
        Then the old deletion is not resumed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L230-L236
        """
        await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        await self.route(
            "calendario",
            {"acao": "remover", "data": self.args["data"]},
            "Apague o almoço",
        )
        output, _ = await self.route(
            AUTHOR_FUNCTION,
            {"nome": "Deivid"},
            "Sou Deivid",
            history=[{"role": "model", "text": "Quer conversar sobre outra coisa?"}],
        )
        self.assertIn("Não há uma criação ou remoção", self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)

    async def test_person_cannot_delete_other_person_or_an_unowned_event_even_by_id(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When the caller targets someone else's or an unowned event by ID,
        Then deletion is denied.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L238-L247
        """
        for owner, status in [
            ({"id": "jessica", "name": "Jessica"}, "not_owned"),
            (None, "unowned"),
        ]:
            args = dict(self.args, titulo=status)
            created = await self.calendar.execute(args, author=owner)
            output, _ = await self.route(
                "calendario",
                {"acao": "remover", "data": args["data"], "id": created["event_id"]},
                "Remova esse evento",
                {"phase": "known", "speaker_id": "Deivid-Souza"},
            )
            panels = [
                x
                for x in output
                if isinstance(x, dict) and x.get("event") == "calendar"
            ]
            self.assertEqual(panels[-1]["data"]["status"], status)
            self.assertNotIn("Removi", self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 2)

    async def test_bulk_removal_preserves_other_people_unowned_events_and_their_reminders(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When an owner removes their whole agenda,
        Then other owners' events, unowned records and their reminders survive.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L249-L259
        """
        for owner in (
            {"id": "deivid", "name": "Deivid"},
            {"id": "jessica", "name": "Jessica"},
            None,
        ):
            await self.calendar.execute(
                dict(self.args, titulo=owner["name"] if owner else "Antigo"),
                author=owner,
            )
        output, _ = await self.route(
            "calendario",
            {"acao": "remover_todos", "escopo": "agenda"},
            "Apague todos",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        remaining = self.calendar.store.routing_snapshot()["events"]
        self.assertEqual({r["author_id"] for r in remaining}, {"jessica", ""})
        self.assertIn("outras pessoas ou sem autoria foram mantidos", self.text(output))
        with self.calendar.store.connect() as conn:
            statuses = {
                r["author_id"]: r["status"]
                for r in conn.execute("SELECT author_id,status FROM calendar_reminders")
            }
        self.assertEqual(statuses, {"deivid": "cancelled", "jessica": "queued"})

    async def test_missing_identity_is_rejected_by_service_and_storage_before_deletion(
        self,
    ) -> None:
        """Given a household with registered and unidentified speakers,
        When both service and storage receive a deletion without identity,
        Then both reject it before mutation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_workflow.py#L261-L268
        """
        await self.calendar.execute(
            self.args, author={"id": "deivid", "name": "Deivid"}
        )
        args = {"acao": "remover_todos", "escopo": "agenda"}
        with self.assertRaises(CalendarError):
            await self.calendar.execute(args)
        with self.assertRaises(CalendarError):
            self.calendar.store.apply_and_read(validate_arguments(args))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)
