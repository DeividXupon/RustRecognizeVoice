"""Behavior tests for ntfy settings."""

import httpx
from tests.support.people import PeopleWorkflowFixture
from xupon.adapters.notifications.ntfy.onboarding import NtfyTestPublisher
from xupon.features.people.profiles import PeopleStore
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleWorkflow


class VoiceNotificationTests(PeopleWorkflowFixture):
    async def test_confirmation_requires_due_time_positive_receipt_and_correct_person(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When receipt confirmation is attempted,
        Then confirmation requires the due time, positive receipt and correct person.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L113-L131
        """
        await self.route(
            "calendario",
            self.args,
            "Crie almoço",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        request = {"acao": "confirmar_recebimento"}
        output, _ = await self.route(
            NOTIFICATION_FUNCTION, request, "Recebi a notificação"
        )
        self.assertIn("mais tarde", self.text(output))
        self.clock[0] = 2601
        output, _ = await self.route(
            NOTIFICATION_FUNCTION, request, "Não recebi a notificação"
        )
        self.assertNotIn("status", self.store.get("deivid")["notifications"])
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "confirmar_recebimento", "nome": "Jessica"},
            "Jessica recebeu a notificação",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertIn("não corresponde", self.text(output))
        self.assertNotIn("status", self.store.get("deivid")["notifications"])
        output, _ = await self.route(
            NOTIFICATION_FUNCTION, request, "Recebi a notificação de teste"
        )
        self.assertIn("Recebimento confirmado", self.text(output))
        self.assertEqual(
            PeopleStore(self.store.directory).get("deivid")["notifications"]["status"],
            "confirmed",
        )
        output, _ = await self.route(
            "calendario",
            dict(self.args, titulo="Outro"),
            "Crie outro almoço",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertNotIn("baixe", self.text(output))
        self.assertEqual(len(self.sent), 1)

    async def test_failed_ntfy_does_not_undo_event_or_claim_test_sent(self) -> None:
        """Given a voice request involving personal notifications,
        When notification setup fails after calendar creation,
        Then the event survives and no successful test is reported.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L133-L140
        """
        self.notifications.publisher = NtfyTestPublisher(
            httpx.MockTransport(lambda r: httpx.Response(503))
        )
        output, _ = await self.route(
            "calendario",
            self.args,
            "Crie almoço",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertIn("Anotei", self.text(output))
        self.assertIn("não consegui confirmar", self.text(output))
        self.assertNotIn("Agendei", self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()["total"], 1)
        self.assertNotIn("status", self.store.get("deivid")["notifications"])

    async def test_ntfy_does_not_confirm_from_name_or_unrelated_receipt_or_generic_yes(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When the user gives a name, unrelated receipt or generic affirmation,
        Then the profile remains unconfirmed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L142-L154
        """
        await self.route(
            "calendario",
            self.args,
            "Crie almoço",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.clock[0] = 2601
        for question, previous in [
            ("Sou Deivid", "Você se refere a Deivid?"),
            ("Chegou", ""),
            ("Recebi a encomenda", ""),
            ("Sim", "O teste de notificação está agendado. Quer ajuda?"),
        ]:
            await self.route(
                NOTIFICATION_FUNCTION,
                {"acao": "confirmar_recebimento"},
                question,
                history=[{"role": "model", "text": previous}],
            )
            state = self.store.get("deivid")["notifications"]
            self.assertNotIn("status", state)
            self.assertFalse(state.get("confirmed_at"))
        await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "confirmar_recebimento"},
            "Sim",
            history=[
                {
                    "role": "model",
                    "text": "Você recebeu a notificação de teste no ntfy?",
                }
            ],
        )
        self.assertEqual(
            self.store.get("deivid")["notifications"]["confirmation_source"], "voice"
        )

    async def test_unregistered_profile_repeats_setup_without_duplicate_test_then_reschedules_after_due(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When an unconfirmed person repeats setup,
        Then the pending test is reused until a later test can be scheduled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L156-L172
        """
        speaker = {"phase": "known", "speaker_id": "Deivid-Souza"}
        await self.route("calendario", self.args, "Crie almoço", speaker)
        self.clock[0] += 120
        output, _ = await self.route(
            "calendario", dict(self.args, titulo="Jantar"), "Crie jantar", speaker
        )
        self.assertIn("baixe o aplicativo ntfy", self.text(output))
        self.assertIn("já está agendado", self.text(output))
        self.assertNotIn("daqui a dez minutos", self.text(output))
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(
            any(isinstance(x, dict) and x.get("event") == "ntfy" for x in output)
        )
        self.clock[0] = 2601
        output, _ = await self.route(
            "calendario", dict(self.args, titulo="Viagem"), "Crie viagem", speaker
        )
        self.assertIn("baixe o aplicativo ntfy", self.text(output))
        self.assertIn("daqui a dez minutos", self.text(output))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(int(self.sent[-1].headers["At"]), 3201)
        self.assertNotIn("status", self.store.get("deivid")["notifications"])

    async def test_ntfy_ignores_unrequested_tool_calls(self) -> None:
        """Given a voice request involving personal notifications,
        When the model proposes an unsolicited notification call,
        Then the tool has no effect.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L174-L185
        """
        speaker = {"phase": "known", "speaker_id": "Deivid-Souza"}
        for text in (
            "Quero me cadastrar",
            "Abra a configuração",
            "O que é ntfy?",
            "Não abra a configuração do ntfy",
            "Crie um evento chamado Notificações",
        ):
            for action in ("mostrar_configuracao", "reenviar_teste"):
                with self.subTest(text=text, action=action):
                    output, requests = await self.route(
                        NOTIFICATION_FUNCTION, {"acao": action}, text, speaker
                    )
                    self.assertFalse(any(isinstance(item, dict) for item in output))
                    declarations = requests[0]["tools"][0]["functionDeclarations"]
                    self.assertNotIn(
                        NOTIFICATION_FUNCTION, [tool["name"] for tool in declarations]
                    )
        self.assertEqual(self.sent, [])
        self.assertNotIn("notification_request", self.store.session(self.session))

    async def test_voice_can_open_settings_without_sending_or_confirming_a_test(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When the user asks to open notification settings,
        Then the panel opens without sending or confirming a test.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L187-L193
        """
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao"},
            "Abra a configuração do ntfy",
        )
        panels = [x for x in output if isinstance(x, dict) and x.get("event") == "ntfy"]
        self.assertEqual([x["phase"] for x in panels], ["searching", "done"])
        self.assertEqual(panels[-1]["data"]["people"], [])
        self.assertEqual(self.sent, [])
        self.assertNotIn("status", self.store.get("deivid")["notifications"])

    async def test_settings_are_scoped_to_current_requester_not_previous_onboarding(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When a different person asks to see settings,
        Then only the current requester's settings are shown.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L195-L208
        """
        self.store.session(
            self.session, lambda s: s.update(notification_person="jessica")
        )
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao"},
            "Abra a configuração do ntfy",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        panels = [x for x in output if isinstance(x, dict) and x.get("event") == "ntfy"]
        self.assertEqual([p["id"] for p in panels[-1]["data"]["people"]], ["deivid"])
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao"},
            "Abra as notificações",
        )
        self.assertIn("De quem", self.text(output))
        self.assertTrue(
            all(
                not x["data"]["people"]
                for x in output
                if isinstance(x, dict) and x.get("event") == "ntfy"
            )
        )
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao", "nome": "Jessica"},
            "Jessica",
            history=[{"role": "model", "text": self.text(output)}],
        )
        panels = [x for x in output if isinstance(x, dict) and x.get("event") == "ntfy"]
        self.assertEqual([p["id"] for p in panels[-1]["data"]["people"]], ["jessica"])
        self.assertEqual(self.sent, [])

    async def test_ntfy_identity_continuation_does_not_ask_model_again_or_confirm_registration(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When identity is supplied during notification setup,
        Then the original request resumes without another model call or registration confirmation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L210-L229
        """
        self.store.session(
            self.session, lambda s: s.update(notification_person="jessica")
        )
        output, _ = await self.route(
            NOTIFICATION_FUNCTION, {"acao": "mostrar_configuracao"}, "Abra o ntfy"
        )
        history = [{"role": "model", "text": self.text(output)}]
        # Reading the name must bypass the model, regardless of its preferred action.
        output, requests = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "confirmar_recebimento"},
            "Eu, o David.",
            history=history,
        )
        self.assertEqual(requests, [])
        self.assertEqual(self.text(output), "Você se refere a Deivid?")
        self.assertTrue(
            all(
                not x["data"]["people"]
                for x in output
                if isinstance(x, dict) and x.get("event") == "ntfy"
            )
        )
        history.append({"role": "model", "text": self.text(output)})
        self.people = PeopleWorkflow(
            PeopleStore(self.store.directory, clock=lambda: self.clock[0]),
            self.notifications,
        )
        output, requests = await self.route(
            NOTIFICATION_FUNCTION, {"acao": "reenviar_teste"}, "Sim", history=history
        )
        self.assertEqual(requests, [])
        self.assertIn("Abri a configuração do ntfy de Deivid", self.text(output))
        panels = [x for x in output if isinstance(x, dict) and x.get("event") == "ntfy"]
        self.assertEqual([p["id"] for p in panels[-1]["data"]["people"]], ["deivid"])
        self.assertNotIn("notification_request", self.store.session(self.session))
        self.assertNotIn("status", self.store.get("deivid")["notifications"])
        self.assertEqual(self.sent, [])

    async def test_ntfy_exact_and_spelled_names_resume_directly(self) -> None:
        """Given a voice request involving personal notifications,
        When the user gives an exact or spelled profile name,
        Then setup resumes for the matching person.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L231-L239
        """
        for name in ("Deivid", "É o D-E-I-V-I-D, Deivid.", "Eu sou a Jessica"):
            with self.subTest(name=name):
                output, _ = await self.route(
                    NOTIFICATION_FUNCTION,
                    {"acao": "mostrar_configuracao"},
                    "Abra o ntfy",
                )
                output, requests = await self.route(
                    NOTIFICATION_FUNCTION,
                    {"acao": "mostrar_configuracao"},
                    name,
                    history=[{"role": "model", "text": self.text(output)}],
                )
                self.assertEqual(requests, [])
                self.assertIn("Abri a configuração", self.text(output))
        self.assertEqual(self.sent, [])

    async def test_ntfy_declining_suggestion_does_not_show_any_profile(self) -> None:
        """Given a voice request involving personal notifications,
        When a suggested identity is declined,
        Then no profile is exposed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L241-L249
        """
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao", "nome": "David"},
            "Abra a configuração do ntfy para David",
        )
        self.assertEqual(self.text(output), "Você se refere a Deivid?")
        output, requests = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao", "nome": "Deivid"},
            "Não",
            history=[{"role": "model", "text": self.text(output)}],
        )
        self.assertEqual(requests, [])
        self.assertEqual(self.text(output), "De quem é a configuração do ntfy?")
        self.assertTrue(
            all(
                not x["data"]["people"]
                for x in output
                if isinstance(x, dict) and x.get("event") == "ntfy"
            )
        )
        self.assertIsNone(
            self.store.session(self.session).get("notification_suggestion")
        )

    async def test_ntfy_identity_does_not_resume_after_topic_or_session_change(
        self,
    ) -> None:
        """Given a voice request involving personal notifications,
        When the topic or session changes before identification,
        Then the previous request cannot resume.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L251-L258
        """
        await self.route(
            NOTIFICATION_FUNCTION, {"acao": "mostrar_configuracao"}, "Abra o ntfy"
        )
        turn = await self.people.turn(
            self.session, None, "Deivid", [{"role": "model", "text": "Outro assunto."}]
        )
        self.assertIsNone(turn.notification_identity_call())
        self.assertNotIn("notification_request", turn.state())
        await self.route(
            NOTIFICATION_FUNCTION, {"acao": "mostrar_configuracao"}, "Abra o ntfy"
        )
        turn = await self.people.turn(
            "b" * 32,
            None,
            "Deivid",
            [{"role": "model", "text": "De quem é a configuração do ntfy?"}],
        )
        self.assertIsNone(turn.notification_identity_call())

    async def test_ntfy_confirmed_name_cannot_override_recognized_speaker(self) -> None:
        """Given a voice request involving personal notifications,
        When a claimed name conflicts with the recognized speaker,
        Then confirmation cannot substitute the claimed identity.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L260-L264
        """
        output, _ = await self.route(
            NOTIFICATION_FUNCTION,
            {"acao": "mostrar_configuracao", "nome": "Jessica"},
            "Abra a configuração do ntfy da Jessica",
            {"phase": "known", "speaker_id": "Deivid-Souza"},
        )
        self.assertIn("não corresponde", self.text(output))
        self.assertTrue(
            all(
                not x["data"]["people"]
                for x in output
                if isinstance(x, dict) and x.get("event") == "ntfy"
            )
        )
