"""Behavior tests for pipeline."""

from pathlib import Path
import threading
from tests.support.turns import SILENT_INPUT, VOICE_INPUT, wait_until
from tests.support.voice_turn import ConversationFixture


class ConversationTests(ConversationFixture):
    def test_registration_turns_open_capture_after_prompt_and_keep_names_out_of_chat(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a private registration prompt completes,
        Then capture follows the prompt and personal names stay outside chat history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L871-L896
        """
        from xupon.features.people.profiles import PeopleStore
        from xupon.features.people.registration import READINGS

        c = self.conversation
        c.interview.store = PeopleStore(Path(self.folder.name) / "people")
        c.interview.name_parser = lambda *args: dict(acao="nome", nome="Ana Silva")
        c.wake(0)
        c.interview.review_parser = lambda *args: dict(acao="usar")
        utterances = ["Xupon, quero cadastrar uma pessoa", "Ana Silva", "Sim"]
        for text in READINGS:
            utterances.extend((text, "Para mim ficou ótimo, vamos continuar."))
        utterances.extend(("Nenhuma", "jardim de casa"))
        for text in utterances:
            self.assertTrue(c.busy)
            c.feed(c.sequence + 1, VOICE_INPUT * 4)
            c._transcription("transcription", id=c.id, phase="capturing", text=text)
            self.complete_input(text)
            if c.interview.pending_result is not None:
                self.assertTrue(
                    wait_until(lambda: not c.interview.pending_result.empty())
                )
                c.poll()
            self.assertTrue(c.runtime.starts[-1].local_reply)
            self.assertFalse(c.busy)
            self.complete_reply(c.runtime.starts[-1].local_reply)
        self.assertEqual(c.memory.records, [])
        self.assertNotIn("jardim de casa", str(self.events))
        self.assertEqual(len(c.interview.store.profiles()[0]["readings"]), 3)

    def test_late_speaker_result_updates_current_turn_separately_from_history(
        self,
    ) -> None:
        """Given an active voice conversation,
        When speaker identity arrives late for the active turn,
        Then the current identity updates separately from history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L898-L927
        """
        c = self.conversation
        release = threading.Event()
        started = threading.Event()
        self.addCleanup(release.set)

        def identify(pcm, cancelled=None):
            started.set()
            release.wait(2)
            return dict(phase="known", speaker_id="locutor-teste", message="")

        self.speaker_api.identify = identify
        c.wake(0)
        c.feed(1, VOICE_INPUT * 4)
        self.complete_input("Pergunta")
        self.assertTrue(started.wait(1))
        self.assertEqual(c.runtime.starts[-1].question, "Pergunta")
        self.assertEqual(c.runtime.starts[-1].history, [])
        self.assertFalse(
            any(e["event"] == "speaker" and e["phase"] == "known" for e in self.events)
        )
        release.set()
        self.assertTrue(wait_until(lambda: not c.speakers.results.empty()))
        c.poll()
        event = [e for e in self.events if e["event"] == "speaker"][-1]
        self.assertEqual(event["speaker_id"], "locutor-teste")
        self.assertEqual(event["id"], c.id)
        previous_turn = c.runtime.starts[-1]
        self.assertEqual(previous_turn.speaker["speaker_id"], "locutor-teste")
        c.wake(0)
        self.assertEqual(c.speaker_state["speaker_id"], "")
        c._publish(
            "speaker", id=c.id - 1, phase="known", speaker_id="outra-voz", message=""
        )
        self.assertEqual(c.speaker_state["speaker_id"], "")
        self.assertEqual(previous_turn.speaker["speaker_id"], "locutor-teste")

    def test_speaker_events_from_previous_turn_are_rejected_and_input_loss_cancels_identity(
        self,
    ) -> None:
        """Given an active voice conversation,
        When identity arrives for an old turn or input is lost,
        Then stale events are ignored and pending identification is cancelled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L929-L940
        """
        c = self.conversation
        c.wake(0)
        c._publish("speaker", id=c.id, phase="known", speaker_id="antigo", message="")
        c.wake(0)
        c.poll()
        self.assertFalse(any(e.get("speaker_id") == "antigo" for e in self.events))
        c.input_lost()
        c._publish("speaker", id=c.id, phase="known", speaker_id="antigo", message="")
        c.poll()
        self.assertFalse(any(e.get("speaker_id") == "antigo" for e in self.events))
        self.assertIsNone(c.speakers.current)

    def test_speaker_error_callback_does_not_end_conversation(self) -> None:
        """Given an active voice conversation,
        When the identity provider reports an error,
        Then the conversation can continue.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L942-L949
        """
        c = self.conversation
        c.wake(0)
        c._transcription(
            "speaker",
            id=c.id,
            phase="error",
            speaker_id="",
            message="Falha de identificação",
        )
        self.assertTrue(c.busy)
        self.assertFalse(c.metrics.written)
        self.complete_input("Pergunta")
        self.assertEqual(c.runtime.starts[-1].question, "Pergunta")

    def test_followup_window_starts_after_playback_completion_and_expires_after_ten_seconds(
        self,
    ) -> None:
        """Given an active voice conversation,
        When playback drains,
        Then the follow-up window opens and expires ten seconds later.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L951-L971
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=c.id, phase="done", text="Resposta")
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.clock[0] = 5
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()
        self.assertEqual(c.followup_deadline, 15)
        self.assertEqual(self.events[-1]["remaining_seconds"], 10)
        self.clock[0] = 14.99
        c.poll()
        self.assertIsNotNone(c.followup_deadline)
        self.clock[0] = 15
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.assertEqual(len(c.history), 1)
        self.assertEqual(c.history[0]["question"], "Pergunta")
        self.assertEqual(self.events[-1]["remaining_seconds"], 0)

    def test_farewell_occurs_once_only_on_expiry_and_keeps_conversation_context(
        self,
    ) -> None:
        """Given an active voice conversation,
        When the follow-up deadline expires,
        Then one farewell occurs and conversation memory survives.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L973-L995
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        context = (self.memory.session_id, self.memory.expires_at, list(c.history))
        self.clock[0] = 9.99
        c.poll()
        self.assertFalse(c.runtime.farewells)
        self.clock[0] = 10
        c.poll()
        c.feed(1, SILENT_INPUT)
        c.poll()
        self.assertEqual(len(c.runtime.farewells), 1)
        request_id, valid = c.runtime.farewells[0]
        self.assertTrue(valid())
        c._publish("farewell_started", id=request_id, message="Por ora… é tudo.")
        c._publish("voice", id=request_id, phase="done")
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.assertEqual(
            context, (self.memory.session_id, self.memory.expires_at, c.history)
        )
        c.wake(c.sequence)
        self.assertFalse(valid())

    def test_farewell_group_follows_latest_response_and_missing_group_is_silent(
        self,
    ) -> None:
        """Given an active voice conversation,
        When the last reply changes farewell group or the group is unavailable,
        Then the latest group is used or no farewell plays.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L997-L1007
        """
        c = self.conversation
        for kind in ("incomplete", "answered", None):
            c.wake(c.sequence)
            self.complete_input()
            c._publish("answer", id=c.id, phase="done", text="Resposta")
            c._publish(
                "_response_complete", id=c.id, outcome="done", farewell_kind=kind
            )
            c.poll()
            self.clock[0] += 11
            c.poll()
        self.assertEqual(c.runtime.farewell_kinds, ["incomplete", "answered"])

    def test_farewell_is_suppressed_after_space_voice_failure_or_input_loss(
        self,
    ) -> None:
        """Given an active voice conversation,
        When space, voice failure or lost input interrupts the response,
        Then no farewell plays afterward.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1009-L1025
        """
        c = self.conversation
        for reason in ("space", "voice_error", "input_lost", "no_voice"):
            with self.subTest(reason=reason):
                c.voice_enabled = reason != "no_voice"
                c.wake(c.sequence)
                self.complete_input()
                c._publish("answer", id=c.id, phase="done", text="Resposta")
                c._publish(
                    "_response_complete",
                    id=c.id,
                    outcome="voice_error" if reason == "voice_error" else "done",
                )
                c.poll()
                if reason == "space":
                    c.stop_voice()
                elif reason == "input_lost":
                    c.input_lost()
                self.clock[0] += 11
                c.poll()
                self.assertFalse(c.runtime.farewells)

    def test_followup_requires_confirmed_speech_and_preserves_preroll_in_stt_audio(
        self,
    ) -> None:
        """Given an active voice conversation,
        When speech is detected during follow-up,
        Then confirmation is required and the recognizer receives preroll.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1027-L1044
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        c.feed(1, SILENT_INPUT)
        c.feed(2, SILENT_INPUT)
        c.feed(3, VOICE_INPUT)
        self.assertEqual(c.id, 1)
        self.assertFalse(self.api.streams)
        c.feed(4, VOICE_INPUT)
        self.assertEqual(c.id, 2)
        self.assertTrue(c.busy)
        self.assertEqual(self.api.streams[0].audio, SILENT_INPUT * 2 + VOICE_INPUT * 2)
        starts = [e for e in self.events if e["event"] == "turn_started"]
        self.assertEqual(starts[-1]["trigger"], "followup")
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.runtime.farewells)

    def test_speech_after_expired_deadline_cannot_start_a_followup_before_next_poll(
        self,
    ) -> None:
        """Given an active voice conversation,
        When speech begins after the listening deadline but before polling,
        Then it cannot start a follow-up.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1046-L1056
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        self.clock[0] = 10.1
        c.feed(1, VOICE_INPUT)
        c.feed(2, VOICE_INPUT)
        self.assertEqual(c.id, 1)
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(self.api.streams)

    def test_word_started_before_deadline_can_finish_onset_confirmation_after_deadline(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a word begins before the deadline,
        Then its onset confirmation can finish after the deadline.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1058-L1069
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        self.clock[0] = 9.95
        c.feed(1, VOICE_INPUT)
        self.clock[0] = 10.03
        c.poll()
        self.assertIsNotNone(c.followup_deadline)
        c.feed(2, VOICE_INPUT)
        self.assertEqual(c.id, 2)
