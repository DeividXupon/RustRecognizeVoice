import unittest

from xupon.conversation.memory import ConversationMemory
from xupon.conversation.legacy_memory import LegacyConversationMemory


class LegacyMemoryTests(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.events = []
        self.context = LegacyConversationMemory(
            self.memory, lambda event, **fields: self.events.append(dict(event=event, **fields)))
        self.addCleanup(self.context.close)

    def complete(self, request_id, question, answer):
        self.assertTrue(self.context.activate(request_id))
        history = self.context.begin(request_id, question)
        self.context.record(request_id, "done", answer)
        return history

    def test_new_wake_and_device_recovery_preserve_context_until_expiration(self):
        self.assertEqual(self.complete(1, "Minha cor é azul", "[enfase] Azul, entendido."), [])
        self.clock[0] = 57 * 60
        self.context.interrupt(discard=True, mark=False)
        self.context.poll()
        history = self.complete(2, "Qual era minha cor?", "Azul.")
        self.assertEqual(history, [
            {"role": "user", "text": "Minha cor é azul"},
            {"role": "model", "text": "Azul, entendido."},
        ])
        self.assertEqual(self.memory.expires_at, 77 * 60)
        self.clock[0] = 77 * 60
        self.context.poll()
        self.assertEqual(self.complete(3, "Conversa nova", "Olá."), [])

    def test_blank_or_duplicate_transcript_does_not_start_or_extend_context(self):
        self.context.activate(1)
        self.assertIsNone(self.context.begin(1, "  "))
        self.assertFalse(self.memory.records)
        self.context.begin(1, "Pergunta")
        expires = self.memory.expires_at
        self.clock[0] = 59 * 60
        self.assertIsNone(self.context.begin(1, "Pergunta duplicada"))
        self.assertEqual(len(self.memory.records), 1)
        self.assertEqual(self.memory.expires_at, expires)

    def test_interrupted_answer_is_cleaned_and_late_result_cannot_change_new_turn(self):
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

    def test_space_preserves_later_answer_and_failed_answer_does_not_erase_question(self):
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

    def test_status_is_global_and_updates_once_per_minute_or_change(self):
        self.context.poll()
        self.assertFalse(self.events[-1]["active"])
        self.complete(1, "Pergunta", "Resposta")
        active = self.events[-1]
        self.assertTrue(active["active"])
        self.assertEqual(active["remaining_seconds"], 3600)
        self.assertNotIn("id", active)
        count = len(self.events)
        self.clock[0] = 59
        self.context.poll()
        self.assertEqual(len(self.events), count)
        self.clock[0] = 60
        self.context.poll()
        self.assertEqual(self.events[-1]["remaining_seconds"], 3540)


if __name__ == "__main__":
    unittest.main()
