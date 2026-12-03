"""Behavior tests for pipeline."""

from pathlib import Path
from unittest.mock import patch
from xupon.conversation.memory import ConversationMemory
from tests.support.voice_turn import ConversationFixture


class ConversationTests(ConversationFixture):
    def test_new_session_retires_the_active_reply(self) -> None:
        """Given an unfinished reply and active memory,
        When the terminal requests a new session,
        Then stale results cannot refill memory and the next turn starts with empty history.

        Source: docs/engineering/voice-interaction.md#response-interruption-and-memory
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Pergunta antiga")
        retired = c.id
        previous = self.memory.session_id
        reset = []
        self.memory.on_expire = lambda: reset.append(True)
        c._publish("answer", id=retired, phase="done", text="Resposta atrasada")

        c.reset_context()
        c.poll()
        self.assertEqual(reset, [True])
        self.assertEqual(self.memory.active_session_id, "")
        self.assertFalse(c.history)
        self.assertFalse(c.response_active)
        self.assertIn({"event": "session_reset", "id": retired}, self.events)
        self.assertFalse(any(e.get("text") == "Resposta atrasada" for e in self.events))

        self.assertTrue(c.submit_text("Pergunta nova"))
        turn = c.runtime.starts[-1]
        self.assertGreater(turn.id, retired)
        self.assertEqual(turn.history, [])
        self.assertNotEqual(turn.conversation_id, previous)

    def test_voice_topic_change_updates_uuid_timer_and_blocks_old_callbacks(
        self,
    ) -> None:
        """Given an active voice conversation,
        When the speaker changes topics,
        Then the session ID and timer update and obsolete callbacks are ignored.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1071-L1097
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Informação antiga")
        self.complete_reply("Resposta antiga")
        self.assertFalse(any(e["event"] == "context_reset" for e in self.events))
        old = self.memory.session_id
        self.clock[0] = 14 * 60
        c.wake(c.sequence)
        self.complete_input(
            "Xupon, quero falar de outra coisa. Qual é a capital do Japão?"
        )
        turn = c.runtime.starts[-1]
        self.assertEqual(turn.history, [])
        self.assertNotEqual(turn.conversation_id, old)
        self.assertEqual(self.memory.remaining_seconds, 15 * 60)
        c._publish("answer", id=1, phase="done", text="Callback antigo")
        c.poll()
        self.assertEqual(len(c.history), 1)
        self.assertNotIn("antigo", str(c.history))
        status = [e for e in self.events if e["event"] == "context"][-1]
        self.assertEqual(status["session_id"], turn.conversation_id)
        self.assertEqual(status["remaining_seconds"], 15 * 60)
        resets = [e for e in self.events if e["event"] == "context_reset"]
        self.assertEqual(
            resets, [dict(event="context_reset", session_id=turn.conversation_id)]
        )
        self.assertLess(self.events.index(status), self.events.index(resets[0]))
        c.poll()
        c._transcription(
            "transcription", id=c.id, phase="done", text="Vamos mudar de assunto"
        )
        self.assertEqual(
            len([e for e in self.events if e["event"] == "context_reset"]), 1
        )

    def test_all_turns_survive_listening_window_and_expiration_starts_new_context(
        self,
    ) -> None:
        """Given an active voice conversation,
        When the listening window closes before memory expires,
        Then all turns survive until context expiry starts a new conversation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1099-L1128
        """
        c = self.conversation
        for number in range(1, 8):
            c.wake(c.sequence)
            self.complete_input(f"Pergunta {number}")
            self.complete_reply(f"Resposta {number}")
        self.assertEqual(
            [e["question"] for e in c.history], [f"Pergunta {i}" for i in range(1, 8)]
        )
        c.wake(c.sequence)
        self.complete_input("Seguinte")
        history = c.runtime.starts[-1].history
        self.assertEqual(len(history), 14)
        self.assertEqual(history[0]["text"], "Pergunta 1")
        self.complete_reply()
        self.clock[0] = 11
        c.poll()
        c.wake(c.sequence)
        self.complete_input("Ainda a mesma conversa")
        self.assertEqual(len(c.runtime.starts[-1].history), 16)
        self.complete_reply()
        session_id = self.memory.session_id
        self.clock[0] = 15 * 60 + 11
        c.poll()
        self.assertFalse(c.history)
        c.wake(c.sequence)
        self.complete_input("Outra conversa")
        self.assertEqual(c.runtime.starts[-1].history, [])
        self.assertNotEqual(self.memory.session_id, session_id)
        self.assertEqual(c.runtime.starts[-1].conversation_id, self.memory.session_id)
        self.assertNotEqual(
            c.runtime.starts[-1].conversation_id, c.runtime.starts[-2].conversation_id
        )
        self.assertEqual(self.memory.expires_at, 30 * 60 + 11)

    def test_context_renews_fifteen_minutes_after_each_accepted_question(
        self,
    ) -> None:
        """Given an active voice conversation,
        When accepted questions arrive at minutes 0, 5 and 19,
        Then one session has successive expiry times at minutes 15, 20 and 34.

        Source: docs/engineering/voice-interaction.md#response-interruption-and-memory
        """
        c = self.conversation
        c.wake(0)
        self.assertFalse(self.memory.session_id)
        self.complete_input("")
        self.assertFalse(self.memory.session_id)
        c.wake(0)
        self.complete_input("Lembre da minha pergunta")
        self.complete_reply("Lembro.")
        session_id = self.memory.session_id
        self.assertEqual(self.memory.expires_at, 15 * 60)
        self.assertEqual(c.runtime.starts[-1].conversation_id, session_id)
        self.clock[0] = 5 * 60
        c.poll()
        c.wake(c.sequence)
        self.complete_input("Pergunta cedo")
        self.complete_reply()
        self.assertEqual(self.memory.expires_at, 20 * 60)
        self.clock[0] = 19 * 60
        c.poll()
        c.wake(c.sequence)
        self.assertEqual(self.memory.expires_at, 20 * 60)
        self.complete_input("Continua o que conversamos")
        self.assertEqual(self.memory.expires_at, 34 * 60)
        self.assertEqual(self.memory.session_id, session_id)
        self.assertTrue(
            all(turn.conversation_id == session_id for turn in c.runtime.starts)
        )
        self.assertEqual(
            c.runtime.starts[-1].history[0]["text"], "Lembre da minha pergunta"
        )
        self.complete_reply()
        self.clock[0] = 20 * 60
        c.poll()
        self.assertTrue(c.history)
        self.clock[0] = 34 * 60
        c.poll()
        self.assertFalse(c.history)
        context = [e for e in self.events if e["event"] == "context"][-1]
        self.assertFalse(context["active"])
        self.assertEqual(context["remaining_seconds"], 0)

    def test_empty_capture_and_stt_error_preserve_memory_without_extending_it(
        self,
    ) -> None:
        """Given an active voice conversation,
        When capture is empty or transcription fails,
        Then existing memory is retained without extending the deadline.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1168-L1182
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Primeira pergunta")
        self.complete_reply("Primeira resposta")
        self.clock[0] = 14 * 60
        c.wake(c.sequence)
        self.complete_input("")
        self.assertEqual(self.memory.expires_at, 15 * 60)
        c.wake(c.sequence)
        c.transcriber._complete("error", message="Sem conexão")
        self.assertEqual(len(c.runtime.error_notices), 1)
        self.assertEqual(c.runtime.error_notices[0].id, c.id)
        self.assertEqual(self.memory.expires_at, 15 * 60)
        self.assertEqual(c.history[0]["answer"], "Primeira resposta")

    def test_question_remains_in_context_when_gemini_fails(self) -> None:
        """Given an active voice conversation,
        When the writer fails after receiving a question,
        Then history retains that question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1184-L1195
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Esta pergunta não pode sumir")
        c._publish("answer", id=c.id, phase="error", text="", message="Falha de rede")
        c._publish("_response_complete", id=c.id, outcome="answer_error")
        c.poll()
        self.assertEqual(c.history[0]["question"], "Esta pergunta não pode sumir")
        self.assertEqual(c.history[0]["answer"], "")
        c.wake(c.sequence)
        self.complete_input("Tente responder de novo")
        self.assertEqual(
            c.runtime.starts[-1].history[0]["text"], "Esta pergunta não pode sumir"
        )

    def test_duplicate_final_transcript_does_not_extend_deadline_or_add_a_question(
        self,
    ) -> None:
        """Given an active voice conversation,
        When a final transcript arrives twice,
        Then it cannot extend expiry or add a second question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1197-L1206
        """
        c = self.conversation
        c.wake(0)
        self.complete_input("Pergunta única")
        self.complete_reply()
        self.clock[0] = 14 * 60
        c._transcription("transcription", id=c.id, phase="done", text="Pergunta única")
        self.assertEqual(len(c.history), 1)
        self.assertEqual(len(c.runtime.starts), 1)
        self.assertEqual(self.memory.expires_at, 15 * 60)

    def test_memory_is_flushed_even_if_runtime_shutdown_fails(self) -> None:
        """Given an active voice conversation,
        When runtime shutdown raises,
        Then conversation memory still flushes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L1208-L1222
        """
        c = self.conversation
        saved = Path(self.folder.name) / "conversation.json"
        c.memory.close()
        c.memory = ConversationMemory(saved, clock=lambda: self.clock[0])
        c.wake(0)
        self.complete_input("Pergunta persistida antes de sair")
        self.complete_reply("Resposta persistida")
        with patch.object(
            c.runtime, "close", side_effect=RuntimeError("Falha na saída")
        ):
            with self.assertRaises(RuntimeError):
                c.close()
        restored = ConversationMemory(saved, clock=lambda: self.clock[0])
        self.addCleanup(restored.close)
        self.assertEqual(
            restored.records[0]["question"], "Pergunta persistida antes de sair"
        )
        self.assertEqual(restored.records[0]["answer"], "Resposta persistida")
