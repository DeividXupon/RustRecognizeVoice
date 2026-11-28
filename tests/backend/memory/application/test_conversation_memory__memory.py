"""Behavior tests for conversation memory."""

import unittest
from xupon.conversation.memory import ConversationMemory


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.addCleanup(self.memory.close)

    def test_first_question_starts_sixty_minutes_and_empty_text_never_starts_it(
        self,
    ) -> None:
        """Given a conversation with a controlled clock,
        When the first nonempty question arrives,
        Then a sixty-minute context starts and empty input alone creates none.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L19-L30
        """
        self.assertEqual(self.memory.remaining_seconds, 0)
        self.assertEqual(self.memory.session_id, "")
        for text in ("", "   ", None, 1):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.memory.begin(text)
        self.assertEqual(self.memory.records, [])
        token, history = self.memory.begin("  Qual é a capital?  ")
        self.assertEqual(history, [])
        self.assertEqual(self.memory.remaining_seconds, 3600)
        self.assertEqual(self.memory.expires_at, 4600)
        self.assertEqual(
            self.memory.records,
            [dict(id=token, question="Qual é a capital?", answer="")],
        )

    def test_renewal_at_minute_57_expires_at_minute_77_and_never_shortens_existing_deadline(
        self,
    ) -> None:
        """Given a conversation with a controlled clock,
        When another question arrives at minute 57,
        Then expiry moves to minute 77 and never shortens an existing deadline.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L32-L45
        """
        self.memory.begin("Primeira pergunta")
        session_id = self.memory.session_id
        self.clock[0] += 60
        self.memory.begin("Pergunta no minuto um")
        self.assertEqual(self.memory.expires_at, 1000 + 60 * 60)
        self.clock[0] = 1000 + 57 * 60
        self.memory.begin("Pergunta no minuto 57")
        self.assertEqual(self.memory.expires_at, 1000 + 77 * 60)
        self.assertEqual(self.memory.remaining_seconds, 20 * 60)
        self.assertEqual(self.memory.session_id, session_id)
        self.clock[0] = 1000 + 76 * 60
        self.memory.begin("Pergunta no minuto 76")
        self.assertEqual(self.memory.expires_at, 1000 + 96 * 60)

    def test_exact_expiration_starts_new_session_and_drops_old_tokens(self) -> None:
        """Given a conversation with a controlled clock,
        When a turn starts exactly at expiry,
        Then it gets a fresh session and previous turn tokens are rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L47-L58
        """
        old, _ = self.memory.begin("Antiga")
        self.memory.update(old, "Resposta antiga")
        session_id = self.memory.session_id
        self.clock[0] += 3600
        new, history = self.memory.begin("Nova")
        self.assertEqual(history, [])
        self.assertNotEqual(self.memory.session_id, session_id)
        self.assertNotEqual(old, new)
        self.assertEqual(self.memory.remaining_seconds, 3600)
        self.assertFalse(self.memory.update(old, "Resposta atrasada"))
        self.assertEqual(len(self.memory.records), 1)

    def test_answer_updates_and_reads_never_renew_and_expired_answer_cannot_resurrect_context(
        self,
    ) -> None:
        """Given a conversation with a controlled clock,
        When history is read or an answer updated after expiry,
        Then neither activity renews or resurrects context.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L60-L71
        """
        token, _ = self.memory.begin("Pergunta")
        deadline = self.memory.expires_at
        self.clock[0] += 3590
        self.assertTrue(self.memory.update(token, "Resposta"))
        self.assertEqual(self.memory.expires_at, deadline)
        self.assertEqual(self.memory.remaining_seconds, 10)
        self.clock[0] += 10
        self.assertFalse(self.memory.update(token, "Chegou tarde"))
        self.assertEqual(self.memory.records, [])
        self.assertEqual(self.memory.session_id, "")
        self.assertEqual(self.memory.remaining_seconds, 0)

    def test_all_turns_are_retained_and_current_question_is_not_duplicated_in_history(
        self,
    ) -> None:
        """Given a conversation with a controlled clock,
        When multiple questions accumulate,
        Then all prior turns remain and the current question occurs only once.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L73-L83
        """
        for number in range(12):
            token, history = self.memory.begin(f"Pergunta {number}")
            self.assertEqual(len(history), number * 2)
            self.memory.update(token, f"Resposta {number}")
        token, history = self.memory.begin("Mais uma")
        self.assertEqual(len(self.memory.records), 13)
        self.assertEqual(len(history), 24)
        self.assertEqual(history[0], dict(role="user", text="Pergunta 0"))
        self.assertEqual(history[-1], dict(role="model", text="Resposta 11"))
        self.assertNotIn("Mais uma", [row["text"] for row in history])

    def test_unanswered_question_remains_without_inventing_a_model_reply(self) -> None:
        """Given a conversation with a controlled clock,
        When a question has no answer,
        Then history retains the question without inventing a reply.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L85-L88
        """
        self.memory.begin("Pergunta cuja resposta falhou")
        _, history = self.memory.begin("Tente novamente")
        self.assertEqual(
            history, [dict(role="user", text="Pergunta cuja resposta falhou")]
        )

    def test_interrupted_reply_is_saved_as_passed_and_replaced_without_duplicate_turn(
        self,
    ) -> None:
        """Given a conversation with a controlled clock,
        When an interrupted answer is updated,
        Then the original turn is updated without duplicating the question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L90-L96
        """
        token, _ = self.memory.begin("Uma pergunta")
        self.memory.update(token, "Resposta parcial\n(Resposta interrompida.)")
        self.memory.update(token, "Resposta completa\n(Resposta interrompida.)")
        self.assertEqual(len(self.memory.records), 1)
        _, history = self.memory.begin("Outra pergunta")
        self.assertEqual(
            history[-1]["text"], "Resposta completa\n(Resposta interrompida.)"
        )

    def test_invalid_clocks_and_durations_are_rejected(self) -> None:
        """Given a conversation with a controlled clock,
        When a duration or clock reading is invalid,
        Then the memory rejects it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L98-L105
        """
        for seconds in (None, True, 0, -1, float("nan"), float("inf")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                ConversationMemory(initial_seconds=seconds)
        for clock in (None, True, -1, float("nan"), float("inf")):
            memory = ConversationMemory(clock=lambda: clock)
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                memory.begin("Pergunta")

    def test_overflow_cannot_create_an_infinite_context(self) -> None:
        """Given a conversation with a controlled clock,
        When deadline arithmetic overflows,
        Then the session cannot acquire an infinite deadline.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L107-L113
        """
        memory = ConversationMemory(clock=lambda: 1e308, initial_seconds=1e308)
        with self.assertRaises(ValueError):
            memory.begin("Pergunta")
        self.assertEqual(memory.session_id, "")
        self.assertEqual(memory.records, [])
        self.assertIsNone(memory.expires_at)
