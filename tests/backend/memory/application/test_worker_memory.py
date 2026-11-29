"""Behavior tests for worker memory."""

import unittest
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.legacy_memory import LegacyConversationMemory


class LegacyMemoryTests(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.events = []
        self.context = LegacyConversationMemory(
            self.memory,
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
        )
        self.addCleanup(self.context.close)

    def complete(self, request_id, question, answer):
        self.assertTrue(self.context.activate(request_id))
        history = self.context.begin(request_id, question)
        self.context.record(request_id, "done", answer)
        return history

    def test_new_wake_and_device_recovery_preserve_context_until_expiration(
        self,
    ) -> None:
        """Given a batch conversation with a controlled clock,
        When another wake or device recovery occurs,
        Then conversation context survives until actual expiry.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_memory.py#L22-L35
        """
        self.assertEqual(
            self.complete(1, "Minha cor é azul", "[enfase] Azul, entendido."), []
        )
        self.clock[0] = 14 * 60
        self.context.interrupt(discard=True, mark=False)
        self.context.poll()
        history = self.complete(2, "Qual era minha cor?", "Azul.")
        self.assertEqual(
            history,
            [
                {"role": "user", "text": "Minha cor é azul"},
                {"role": "model", "text": "Azul, entendido."},
            ],
        )
        self.assertEqual(self.memory.expires_at, 29 * 60)
        self.clock[0] = 29 * 60
        self.context.poll()
        self.assertEqual(self.complete(3, "Conversa nova", "Olá."), [])

    def test_blank_or_duplicate_transcript_does_not_start_or_extend_context(
        self,
    ) -> None:
        """Given a batch conversation with a controlled clock,
        When a blank or duplicate transcript arrives,
        Then context is neither started nor extended.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_memory.py#L37-L46
        """
        self.context.activate(1)
        self.assertIsNone(self.context.begin(1, "  "))
        self.assertFalse(self.memory.records)
        self.context.begin(1, "Pergunta")
        expires = self.memory.expires_at
        self.clock[0] = 14 * 60
        self.assertIsNone(self.context.begin(1, "Pergunta duplicada"))
        self.assertEqual(len(self.memory.records), 1)
        self.assertEqual(self.memory.expires_at, expires)

    def test_interrupted_answer_is_cleaned_and_late_result_cannot_change_new_turn(
        self,
    ) -> None:
        """Given a batch conversation with a controlled clock,
        When an interrupted answer returns late,
        Then the cleaned partial is retained and the old result cannot change a new turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_memory.py#L48-L58
        """
        self.context.activate(1)
        self.context.begin(1, "Pergunta")
        self.context.record(1, "generating", "[enfase] Resposta parcial")
        self.context.activate(2)
        self.assertIn("Resposta parcial", self.memory.records[0]["answer"])
        self.assertIn("interrompida", self.memory.records[0]["answer"])
        self.assertNotIn("[enfase]", self.memory.records[0]["answer"])
        self.context.begin(2, "Outra pergunta")
        self.assertFalse(self.context.record(1, "done", "Resposta antiga completa"))
        self.assertEqual(self.memory.records[1]["answer"], "")

    def test_space_preserves_later_answer_and_failed_answer_does_not_erase_question(
        self,
    ) -> None:
        """Given a batch conversation with a controlled clock,
        When space is pressed or the writer fails after the question,
        Then later written text is retained and failure does not erase the question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_memory.py#L60-L72
        """
        self.context.activate(1)
        self.context.begin(1, "Pergunta")
        self.context.record(1, "generating")
        self.context.interrupt()
        self.context.record(1, "done", "Texto completo")
        self.assertIn("Texto completo", self.memory.records[0]["answer"])
        self.assertIn("não presuma", self.memory.records[0]["answer"])
        self.context.activate(2)
        self.context.begin(2, "Pergunta que falhou")
        self.context.record(2, "error")
        self.assertEqual(self.memory.records[1]["question"], "Pergunta que falhou")
        self.assertEqual(self.memory.records[1]["answer"], "")

    def test_status_is_global_and_updates_once_per_minute_or_change(self) -> None:
        """Given a batch conversation with a controlled clock,
        When the worker reports context status repeatedly,
        Then the global indicator updates on change or once per minute.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_memory.py#L74-L88
        """
        self.context.poll()
        self.assertFalse(self.events[-1]["active"])
        self.complete(1, "Pergunta", "Resposta")
        active = self.events[-1]
        self.assertTrue(active["active"])
        self.assertEqual(active["remaining_seconds"], 15 * 60)
        self.assertNotIn("id", active)
        count = len(self.events)
        self.clock[0] = 59
        self.context.poll()
        self.assertEqual(len(self.events), count)
        self.clock[0] = 60
        self.context.poll()
        self.assertEqual(self.events[-1]["remaining_seconds"], 14 * 60)
