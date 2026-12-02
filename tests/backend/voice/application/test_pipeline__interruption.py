"""Behavior tests for pipeline."""

import json
from pathlib import Path
from tests.support.turns import VOICE_INPUT
from tests.support.voice_turn import ConversationFixture


class ConversationTests(ConversationFixture):
    def test_typed_message_replaces_capture_and_keeps_its_literal_text(self) -> None:
        """Given an active voice capture,
        When a keyboard message starts a new turn,
        Then capture ends and the literal message is answered without a microphone follow-up.

        Source: docs/engineering/voice-interaction.md#from-wake-to-a-final-transcript
        """
        c = self.conversation
        self.assertTrue(c.wake(0))
        self.assertTrue(c.submit_text("Xupon é seu nome?"))
        self.assertFalse(c.transcriber.busy)
        self.assertEqual(c.runtime.starts[-1].question, "Xupon é seu nome?")
        self.assertEqual(c.runtime.starts[-1].speaker["phase"], "idle")
        self.complete_reply()
        self.assertIsNone(c.followup_deadline)
        self.assertEqual(c.history[-1]["question"], "Xupon é seu nome?")
        self.assertTrue(c.wake(c.sequence))

    def test_interruption_marks_context_and_stale_results_cannot_change_current_turn(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a new turn interrupts a partial answer,
        Then history marks the interruption and stale results cannot change the new turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1224-L1240
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=1, phase="generating", text="Metade da resposta")
        c.poll()
        c.wake(c.sequence)
        self.assertEqual(c.id, 2)
        self.assertIn("interrompida", c.history[-1]["answer"])
        before = list(self.events)
        c._publish("answer", id=1, phase="done", text="Resposta antiga inteira")
        c._publish("voice", id=1, phase="playing")
        c._publish("_response_complete", id=1, outcome="done")
        c.poll()
        self.assertEqual(self.events, before)
        self.assertEqual(c.answer, "")
        self.assertIsNone(c.followup_deadline)

    def test_space_preserves_text_generation_and_marks_answer_not_fully_heard(
        self,
    ) -> None:
        """Given an active voice conversation,
        When space is pressed while the response is active,
        Then audio stops, text can finish and history marks the answer as partly unheard.

        Source: docs/engineering/voice-interaction.md#response-interruption-and-memory
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c.stop_voice()
        self.assertTrue(c.response_active)
        self.assertEqual(c.runtime.stops, 1)
        self.complete_reply("Resposta escrita completa")
        self.assertIn("Resposta escrita completa", c.history[-1]["answer"])
        self.assertIn("não presuma", c.history[-1]["answer"])

    def test_device_loss_cancels_pending_work_but_keeps_conversation_memory(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a device disappears during pending work,
        Then unfinished audio work is cancelled and conversation history survives.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1253-L1268
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        c.runtime.output.active_turn = 1
        self.host.waiting = True
        c.input_lost()
        self.assertEqual(len(c.history), 1)
        self.assertEqual(c.history[0]["question"], "Pergunta")
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.response_active)
        self.assertFalse(c.wake(c.sequence))
        self.assertEqual(self.events[-1]["phase"], "cancelled")
        self.host.waiting = False
        self.assertTrue(c.wake(c.sequence))

    def test_device_loss_ends_partial_answer_and_rejects_same_turn_late_results(
        self,
    ) -> None:
        """Given an active voice conversation,
        When an incomplete answer loses its device,
        Then late results from that turn are rejected after cancellation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1270-L1300
        """
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=c.id, phase="generating", text="Resposta parcial")
        c.poll()
        self.assertTrue(c.response_active)
        c.input_lost()
        errors = [
            event
            for event in self.events
            if event["event"] == "answer" and event.get("phase") == "error"
        ]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["text"], "Resposta parcial")
        before = list(self.events)
        c._publish("answer", id=c.id, phase="done", text="Resposta antiga completa")
        c._publish("voice", id=c.id, phase="playing")
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()
        self.assertEqual(self.events, before)
        self.assertEqual(c.answer, "Resposta parcial")
        self.assertFalse(c.response_active)
        self.assertEqual(len(c.history), 1)
        self.assertIn("Resposta parcial", c.history[0]["answer"])
        self.assertIn("interrompida", c.history[0]["answer"])
        self.assertIsNone(c.followup_deadline)
        rows = [
            json.loads(line)
            for line in Path(self.folder.name, "metrics.jsonl").read_text().splitlines()
        ]
        self.assertEqual(rows[-1]["outcome"], "input_lost")
        self.assertTrue(c.wake(c.sequence))
        self.complete_input("Pedido novo")
        self.complete_reply("Resposta nova")
        self.assertEqual(c.answer, "Resposta nova")
        self.assertIsNotNone(c.followup_deadline)

    def test_wake_phrase_only_in_followup_rearms_after_old_capture_is_closed(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a follow-up contains just the wake phrase,
        Then the previous capture closes before rearming.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1302-L1326
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Primeiro pedido")
        self.complete_reply("Primeira resposta")
        c.feed(1, VOICE_INPUT)
        c.feed(2, VOICE_INPUT)
        self.assertTrue(c.busy)
        followup_id = c.id
        calls_before = len(c.runtime.starts)
        self.complete_input("Xupon.")
        # _complete emits synchronously and closes the current capture afterward.
        # Rearming from its callback would create a capture that close() erases.
        self.assertFalse(c.busy)
        self.assertEqual(len(c.runtime.starts), calls_before)
        c.poll()
        self.assertTrue(c.busy)
        self.assertGreater(c.id, followup_id)
        self.assertEqual(c.transcriber.request_id, c.id)
        self.assertEqual(c.transcriber.capture.elapsed_ms, 0)
        self.assertEqual(c.history[-1]["question"], "Primeiro pedido")
        self.assertIsNone(c.followup_deadline)
        self.complete_input("Segundo pedido")
        self.assertEqual(c.runtime.starts[-1].question, "Segundo pedido")
        self.assertEqual(c.runtime.starts[-1].history[0]["text"], "Primeiro pedido")

    def test_new_wake_prefix_is_removed_without_truncating_other_words(self) -> None:
        """Given an active voice conversation,
        When a new question starts with the wake word,
        Then the prefix is removed without truncating words that only share its letters.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1328-L1335
        """
        for spoken, expected in [
            ("Xupon, quanto é dois mais dois?", "quanto é dois mais dois?"),
            ("Xuponinho é um nome?", "Xuponinho é um nome?"),
        ]:
            c = self.conversation
            c.wake(c.sequence)
            self.complete_input(spoken)
            self.assertEqual(c.runtime.starts[-1].question, expected)
            self.complete_reply("Resposta")

    def test_wake_is_allowed_during_output_only_with_echo_cancellation(self) -> None:
        """Given an active voice conversation,
        When another wake arrives during output,
        Then it is allowed only when echo cancellation is available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1337-L1342
        """
        c = self.conversation
        c.runtime.output.active_turn = 1
        self.assertFalse(c.suppress_wake)
        self.host.supports_barge_in = False
        self.assertTrue(c.suppress_wake)

    def test_empty_capture_never_calls_llm_and_closes_conversation(self) -> None:
        """Given an active voice conversation,
        When capture ends without speech,
        Then the conversation closes without calling the language model.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1344-L1350
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("")
        self.assertFalse(c.runtime.starts)
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.history)
