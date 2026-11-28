"""Exercise semantic controls where streamed and batch results meet private capture and storage."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from tests.support.turns import FakeHost, wait_until
from tests.support.people import PeopleWorkflowFixture, TEST_SECRET
from tests.support.recognition import FakeApi, TaggedVad, capture
from xupon.conversation.legacy import AnswerWorker
from xupon.conversation.legacy_memory import LegacyConversationMemory
from xupon.conversation.memory import ConversationMemory
from xupon.features.people.profiles import PeopleError
from xupon.features.people.registration import Interview, NAME, digest
from xupon.voice_interaction.capture.onset import SpeechOnset
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from xupon.voice_interaction.turns.pipeline import Conversation

NEW_SESSION = "2" * 32


class RoutedVoiceReply:
    uses_intent_router = supports_research = supports_response_intent = (
        supports_people_context
    ) = True

    def __init__(self, control):
        self.control = control
        self.turns = []

    async def stream(self, text, history, **context):
        self.turns.append((text, history, context.get("turn_id")))
        if self.control is not None:
            yield self.control
        yield (
            NAME
            if self.control and self.control["event"] == "registration_started"
            else "Fresh start."
        )

    def generate(
        self,
        text,
        cancelled,
        *,
        history,
        on_research,
        conversation_id,
        speaker,
        turn_id,
    ):
        self.turns.append((text, history, turn_id))
        on_research(self.control)
        return "Fresh start.", ""

    async def aclose(self):
        pass


class RoutedControlTests(unittest.TestCase):
    def test_reset_rotates_only_the_current_turn_and_rejects_expired_controls(
        self,
    ) -> None:
        """Given a voice pipeline receiving structured control events,
        When reset events include current and expired turns,
        Then only the active turn can rotate the session.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L46-L65
        """
        clock = [10]
        memory = ConversationMemory(clock=lambda: clock[0])
        expirations = []
        memory.on_expire = lambda: expirations.append(clock[0])
        first, _ = memory.begin("Old topic")
        memory.update(first, "Old answer")
        second, history = memory.begin(
            "Start a new conversation", automatic_reset=False
        )
        self.assertEqual(history[-1]["text"], "Old answer")
        self.assertIsNone(memory.restart_turn(first, NEW_SESSION))
        replacement = memory.restart_turn(second, NEW_SESSION)
        self.assertEqual(replacement, NEW_SESSION + ":" + second.split(":")[1])
        self.assertFalse(memory.update(second, "late"))
        self.assertTrue(memory.update(replacement, "Fresh start."))
        self.assertEqual(len(memory.records), 1)
        clock[0] += 4000
        self.assertIsNone(memory.restart_turn(replacement, "a" * 32))
        self.assertEqual(memory.records, [])
        self.assertEqual(expirations, [4010])
        memory.close()

    def streaming(self, control):
        api = RoutedVoiceReply(control)
        events = []
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        memory = ConversationMemory()
        prior, _ = memory.begin("Old topic")
        memory.update(prior, "Old facts")
        c = Conversation(
            lambda event, **payload: events.append((event, payload)),
            FakeHost(),
            FakeApi(),
            answers=api,
            memory=memory,
            onset=SpeechOnset(TaggedVad()),
            config=dict(
                followup_seconds=10,
                audio_queue_chunks=4,
                metrics_file=str(Path(temp.name) / "metrics.jsonl"),
            ),
            transcriber_factory=lambda backend, emit, **kw: CommandTranscriber(
                backend, emit, capture
            ),
        )
        self.addCleanup(c.close)
        return c, api, events

    def test_stream_reset_comes_from_router_even_on_a_paraphrase(self) -> None:
        """Given a voice pipeline receiving structured control events,
        When the speaker paraphrases a reset request,
        Then the router's structured decision starts the new context.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L83-L96
        """
        c, api, events = self.streaming(
            dict(event="routed_reset", session_id=NEW_SESSION)
        )
        c.wake(0)
        c.transcriber._complete("done", text="Can we put the old thread behind us?")

        def finished():
            c.poll()
            return any(
                name == "answer" and fields["phase"] == "done"
                for name, fields in events
            )

        self.assertTrue(wait_until(finished))
        self.assertEqual(c.memory.session_id, NEW_SESSION)
        self.assertEqual(
            c.memory.records,
            [
                {
                    "id": c.memory_token,
                    "question": api.turns[0][0],
                    "answer": "Fresh start.",
                }
            ],
        )
        self.assertEqual(api.turns[0][1][-1]["text"], "Old facts")
        self.assertTrue(api.turns[0][2].endswith(c.memory_token.split(":")[1]))
        self.assertEqual([name for name, _ in events].count("context_reset"), 1)
        self.assertNotIn("routed_reset", [name for name, _ in events])

    def test_only_router_opens_registration_and_private_reply_bypasses_it(self) -> None:
        """Given a voice pipeline receiving structured control events,
        When the user requests registration and answers a private prompt,
        Then only the router opens registration and the private answer bypasses it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L98-L111
        """
        c, api, events = self.streaming(dict(event="registration_started"))
        c.wake(0)
        c.transcriber._complete("done", text="Register me")

        def registration_active():
            c.poll()
            return c.interview.step == "name" and c.id == 2

        self.assertTrue(wait_until(registration_active))
        self.assertEqual([t[0] for t in api.turns], ["Register me"])
        self.assertTrue(
            any(
                name == "registration" and fields["prompt"] == NAME
                for name, fields in events
            )
        )
        c._transcription(
            "transcription", id=c.id, phase="capturing", text="Private Sample Name"
        )
        c.transcriber._complete("done", text="Private Sample Name")
        self.assertNotIn(
            "Private Sample Name", str((events, c.memory.records, api.turns))
        )
        self.assertEqual(len(api.turns), 1)

    def test_structured_answer_keeps_the_session_even_for_an_old_reset_command(
        self,
    ) -> None:
        """Given a voice pipeline receiving structured control events,
        When an old reset phrase gets a structured chat answer,
        Then the active conversation is retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L113-L125
        """
        c, api, events = self.streaming(None)
        session = c.memory.session_id
        c.wake(0)
        c.transcriber._complete("done", text="Start a new conversation")

        def finished():
            c.poll()
            return any(
                name == "answer" and fields["phase"] == "done"
                for name, fields in events
            )

        self.assertTrue(wait_until(finished))
        self.assertEqual(c.memory.session_id, session)
        self.assertEqual(len(c.memory.records), 2)
        self.assertEqual(api.turns[0][0], "Start a new conversation")
        self.assertNotIn("context_reset", [name for name, _ in events])

    def test_passphrase_arriving_after_ttl_is_redacted_and_cannot_resume_the_call(
        self,
    ) -> None:
        """Given a voice pipeline receiving structured control events,
        When a passphrase arrives after the pending authorization expires,
        Then its text is redacted and the old call cannot resume.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L127-L141
        """
        c, api, events = self.streaming(None)
        c.wake(0)
        salt = "01" * 16
        store = Mock()
        store.get.return_value = {
            "secret_verifier": {"salt": salt, "digest": digest(TEST_SECRET, salt)}
        }
        store.by_speaker.return_value = None
        c.interview.store = store
        c.interview.challenge_for("sample", {"name": "calendario"}, c.memory.session_id)
        c.memory.expires_at = 0
        c.transcriber._complete("done", text=TEST_SECRET)
        self.assertFalse(c.interview.step)
        self.assertNotIn("authorized_call", c.speaker_state)
        self.assertFalse(api.turns)
        self.assertNotIn(TEST_SECRET, str((events, c.memory.records)))

    def test_batch_events_update_same_memory_and_suppress_stale_registration(
        self,
    ) -> None:
        """Given a voice pipeline receiving structured control events,
        When batch control events update conversation memory,
        Then the shared session updates and stale registration is suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L143-L174
        """
        memory, events = ConversationMemory(), []
        legacy = LegacyConversationMemory(
            memory, lambda event, **fields: events.append((event, fields))
        )
        self.addCleanup(legacy.close)
        legacy.routed = True
        interview = Interview()
        api = RoutedVoiceReply(dict(event="routed_reset", session_id=NEW_SESSION))

        def publish(event, **fields):
            if event in ("routed_reset", "registration_started"):
                legacy.apply_control(event, fields, interview)
            elif event == "answer":
                legacy.record(fields["id"], fields.get("phase"), fields.get("text", ""))

        worker = AnswerWorker(api, publish)
        self.addCleanup(worker.close)
        legacy.activate(1)
        legacy.begin(1, "Old")
        legacy.record(1, "done", "Facts")
        legacy.activate(2)
        history = legacy.begin(2, "Put that behind us.")
        initial_token = legacy.token
        worker.start(
            2,
            "Put that behind us.",
            history,
            memory.session_id,
            {},
            turn_id=initial_token,
        )

        def finished():
            worker.poll()
            return memory.session_id == NEW_SESSION and bool(
                memory.records[0]["answer"]
            )

        self.assertTrue(wait_until(finished))
        self.assertEqual(
            api.turns, [("Put that behind us.", tuple(history), initial_token)]
        )
        self.assertEqual(len(memory.records), 1)
        self.assertEqual(memory.records[0]["answer"], "Fresh start.")
        self.assertEqual(sum(event == "context_reset" for event, _ in events), 1)
        legacy.activate(3)
        legacy.apply_control("registration_started", {"id": 2}, interview)
        self.assertEqual(interview.step, "")


class RoutedDomainTests(PeopleWorkflowFixture):
    async def test_preferences_require_identity_and_include_only_the_profile_context_section(
        self,
    ) -> None:
        """Given a routed household operation,
        When the writer requests preferences,
        Then verified identity is required and only the profile's context section is supplied.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L178-L186
        """
        path = self.store.directory / "deivid.md"
        with path.open("a", encoding="utf-8") as profile:
            profile.write("Use short replies.\n\n## Notes\nPrivate note.\n")
        known = await self.people.turn(
            self.session, {"phase": "known", "speaker_id": "Deivid-Souza"}, "Hi", []
        )
        self.assertEqual(known.writing_preferences(), "Use short replies.")
        unknown = await self.people.turn(self.session, None, "My name is Deivid", [])
        unknown.actor = self.store.by_name("deivid")
        self.assertEqual(unknown.writing_preferences(), "")

    async def test_compound_reset_issues_the_private_challenge_in_the_new_session(
        self,
    ) -> None:
        """Given a routed household operation,
        When a compound turn resets the session before a private operation,
        Then its challenge belongs to the new session.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L187-L207
        """
        from tests.support.router import RecordedRouter
        from xupon.conversation.routing.coordinator import RouteCoordinator
        from xupon.conversation.routing.replies import RoutedAnswers
        from xupon.conversation.tools import ToolCall, ToolServices
        from xupon.features.people.workflow import NOTIFICATION_FUNCTION

        router = RecordedRouter()
        operation = "open Jessica's ntfy settings"
        router.decisions.append(
            [("conversation.reset", "start over"), ("tools.notifications", operation)]
        )
        router.calls.append(
            ToolCall(
                NOTIFICATION_FUNCTION,
                {"acao": "mostrar_configuracao", "nome": "Jessica"},
            )
        )
        reply = RoutedAnswers(
            RouteCoordinator(router), Mock(), ToolServices(), self.people
        )
        output = [
            item
            async for item in reply.stream(
                "start over and " + operation,
                conversation_id=self.session,
                turn_id="first",
            )
        ]
        controls = [item for item in output if isinstance(item, dict)]
        fresh = next(
            item["session_id"] for item in controls if item["event"] == "routed_reset"
        )
        challenge = next(
            item for item in controls if item["event"] == "secret_required"
        )
        self.assertEqual(challenge["session"], fresh)
        self.assertEqual(challenge["profile_id"], "jessica")
        self.assertEqual(challenge["call"]["question"], operation)
        self.assertFalse(self.sent)

    async def test_sealed_request_cannot_follow_a_session_or_speaker_change(
        self,
    ) -> None:
        """Given a routed household operation,
        When the session or speaker changes before a private step resumes,
        Then the sealed request cannot migrate.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L209-L226
        """
        call = {
            "name": "calendario",
            "args": self.args,
            "question": "Schedule lunch",
            "previous": "",
        }
        for other_session, other_speaker in ((True, False), (False, True)):
            with self.subTest(other_session=other_session, other_speaker=other_speaker):
                interview = Interview(self.store)
                interview.challenge_for("jessica", call, self.session)
                speaker = {}
                self.assertIsNone(interview.answer(TEST_SECRET, speaker, self.session))
                if other_speaker:
                    speaker.update(phase="known", speaker_id="Deivid-Souza")
                with self.assertRaises(PeopleError):
                    await self.people.turn(
                        "b" * 32 if other_session else self.session,
                        speaker,
                        "Approved",
                        [],
                    )
                self.assertNotIn("authorized_call", speaker)
                self.assertNotIn("authorized_session", speaker)
        interview.challenge_for("jessica", call, self.session)
        recognized = dict(phase="known", speaker_id="Deivid-Souza")
        self.assertIsNotNone(interview.answer(TEST_SECRET, recognized, self.session))
        self.assertNotIn("authorized_call", recognized)

    async def test_only_the_final_pending_question_identifies_a_follow_up(self) -> None:
        """Given a routed household operation,
        When multiple questions precede a follow-up,
        Then only the final pending question can bind the response.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L228-L238
        """
        turn = await self.people.turn(self.session, None, "Schedule lunch", [])
        _, prompt = turn.guard_calendar(self.args)
        who = await self.people.turn(
            self.session,
            None,
            "My name is Jessica",
            [{"role": "model", "text": "It is sunny.\n\n" + prompt}],
        )
        self.assertEqual(who.pending_identity_path(), "tools.people")
        self.assertEqual(who.pending_identity_call().arguments, {"nome": "jessica"})
        unrelated = await self.people.turn(
            self.session,
            None,
            "Jessica",
            [{"role": "model", "text": prompt + "\n\nIt is sunny."}],
        )
        self.assertIsNone(unrelated.pending_identity_path())
        self.assertIsNone(unrelated.pending_identity_call())

    async def test_natural_receipt_confirmation_respects_the_test_delivery_time(
        self,
    ) -> None:
        """Given a routed household operation,
        When the speaker reports notification receipt,
        Then confirmation is accepted only at the scheduled delivery time.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_routed_turns.py#L240-L257
        """
        person = self.store.get("deivid")
        await self.notifications.start(person)
        turn = await self.people.turn(
            self.session,
            {"phase": "known", "speaker_id": "Deivid-Souza"},
            "The scheduled ping lit up my phone.",
            [],
        )
        args = {"acao": "confirmar_recebimento"}
        self.assertIsNone(turn.requested_notification_action())
        self.assertFalse(turn.notification_completed("confirmar_recebimento"))
        await turn.notification(args, routed=True)
        self.assertNotIn("status", self.store.get("deivid")["notifications"])
        self.assertFalse(turn.notification_completed("confirmar_recebimento"))
        await turn.notification({"acao": "reenviar_teste"}, routed=True)
        self.assertTrue(turn.notification_completed("reenviar_teste"))
        self.clock[0] += 601
        await turn.notification(args, routed=True)
        self.assertEqual(
            self.store.get("deivid")["notifications"]["status"], "confirmed"
        )
        self.assertTrue(turn.notification_completed("confirmar_recebimento"))
        self.assertEqual(len(self.sent), 1)
