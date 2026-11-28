"""Behavior tests for context reset."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock
from xupon.conversation.memory import ConversationMemory, requests_new_conversation
from xupon.adapters.research.opencode.client import ResearchError
from tests.support.tool_stream import backend, connection, event
from xupon.conversation.legacy_memory import LegacyConversationMemory


class ResetIntentTests(unittest.TestCase):
    def test_explicit_commands_and_new_topic_are_recognized(self) -> None:
        """Given an active conversation,
        When the user issues an explicit reset or changes to a new topic,
        Then the reset request is recognized.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L14-L25
        """
        for text in (
            "quero falar de outra coisa",
            "Eu quero conversar sobre outra coisa.",
            "Vamos mudar de assunto!",
            "Muda de assunto, por favor.",
            "Reseta o contexto",
            "Pode reiniciar a sessão?",
            "Vamos começar do zero.",
            "Xupon, quero falar de outra coisa. Qual é a capital do Japão?",
            "Vamos falar sobre outra coisa agora: me explique fotossíntese.",
            "Quero falar de outra coisa qual é a capital do Japão",
            "Quero começar uma nova conversa",
        ):
            with self.subTest(text=text):
                self.assertTrue(requests_new_conversation(text))

    def test_negated_quoted_hypothetical_and_information_requests_do_not_reset(
        self,
    ) -> None:
        """Given an active conversation,
        When reset words occur in negation, quotation, hypotheticals or an information request,
        Then the current context is retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L27-L37
        """
        for text in (
            "Não quero falar de outra coisa",
            "Não reseta o contexto.",
            'O que significa "quero falar de outra coisa"?',
            '"Quero falar de outra coisa", disse ele.',
            "Se eu quiser mudar de assunto, como faço?",
            "Como posso resetar o contexto?",
            "Quero falar de outra coisa significa o quê?",
            "Reinicie o Windows",
            "Quero falar sobre o mesmo jogo.",
            "Quero falar de outra coisa, mas sem apagar o contexto.",
        ):
            with self.subTest(text=text):
                self.assertFalse(requests_new_conversation(text))

    def test_new_context_persists_and_rejects_late_answers_from_old_session(
        self,
    ) -> None:
        """Given an active conversation,
        When a previous turn returns after reset,
        Then the new context persists and rejects the old answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L39-L59
        """
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "conversation.json"
            now = [1000]
            memory = ConversationMemory(path, clock=lambda: now[0])
            old, _ = memory.begin("Informação antiga")
            memory.update(old, "Resposta antiga")
            old_session = memory.session_id
            now[0] += 57 * 60
            token, history = memory.begin(
                "Quero falar de outra coisa. Qual é a capital do Japão?"
            )
            self.assertEqual(history, [])
            self.assertNotEqual(memory.session_id, old_session)
            self.assertEqual(memory.remaining_seconds, 3600)
            self.assertFalse(memory.update(old, "Callback atrasado"))
            memory.update(token, "Tóquio.")
            memory.close()
            restored = ConversationMemory(path, clock=lambda: now[0])
            self.addCleanup(restored.close)
            self.assertEqual(len(restored.records), 1)
            self.assertEqual(restored.records[0]["answer"], "Tóquio.")
            self.assertNotIn("antiga", path.read_text())

    def test_legacy_updates_context_indicator_and_drops_prior_history(self) -> None:
        """Given an active conversation,
        When legacy mode resets its conversation,
        Then the indicator updates and prior history is removed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L61-L80
        """
        memory = ConversationMemory()
        events = []
        context = LegacyConversationMemory(
            memory, lambda name, **fields: events.append((name, fields))
        )
        self.addCleanup(context.close)
        context.activate(1)
        context.begin(1, "Meu jogo é Majora")
        context.record(1, "done", "Entendido.")
        self.assertFalse(any(name == "context_reset" for name, _ in events))
        old = memory.session_id
        context.activate(2)
        self.assertEqual(context.begin(2, "Vamos mudar de assunto."), [])
        self.assertNotEqual(memory.session_id, old)
        self.assertEqual(events[-1][1]["session_id"], memory.session_id)
        self.assertEqual(events[-1][0], "context_reset")
        self.assertEqual(events[-2][0], "context")
        self.assertEqual(events[-2][1]["turns"], 1)
        context.poll()
        context.begin(2, "Vamos mudar de assunto.")
        self.assertEqual(sum(name == "context_reset" for name, _ in events), 1)


class ResetRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_cleans_opencode_before_gemini_and_forwards_only_new_topic(
        self,
    ) -> None:
        """Given a conversation with a research session,
        When a new topic starts,
        Then the old remote session is cleared before the writer receives the new topic.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L84-L94
        """
        research = backend()
        research.reset_conversation = AsyncMock()
        async with connection([event([{"text": "Tóquio."}])], research) as (
            api,
            requests,
            _,
        ):
            result = [
                x
                async for x in api.stream(
                    "Quero falar de outra coisa. Qual é a capital do Japão?",
                    [{"role": "user", "text": "Dado antigo privado"}],
                    conversation_id="b" * 32,
                )
            ]
        research.reset_conversation.assert_awaited_once_with("b" * 32)
        research.search.assert_not_awaited()
        self.assertEqual(result, ["Tóquio."])
        self.assertNotIn("Dado antigo", json.dumps(requests))
        self.assertEqual(len(requests), 1)

    async def test_remote_cleanup_failure_keeps_fresh_context_and_reports_notice(
        self,
    ) -> None:
        """Given a conversation with a research session,
        When remote cleanup fails,
        Then local context still resets and a notice reports the failure.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L96-L103
        """
        research = backend()
        research.reset_conversation = AsyncMock(
            side_effect=ResearchError("Limpeza pendente.")
        )
        async with connection(
            [event([{"text": "Vamos começar de novo."}])], research
        ) as (api, requests, _):
            result = [
                x
                async for x in api.stream(
                    "Reseta o contexto",
                    [{"role": "user", "text": "Antigo"}],
                    conversation_id="b" * 32,
                )
            ]
        self.assertEqual(result[0]["event"], "notice")
        self.assertEqual(result[-1], "Vamos começar de novo.")
        self.assertNotIn("Antigo", json.dumps(requests))

    async def test_normal_turn_does_not_reset_research(self) -> None:
        """Given a conversation with a research session,
        When the user continues a normal turn,
        Then the research session is retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_context_reset.py#L105-L110
        """
        research = backend()
        research.reset_conversation = AsyncMock()
        async with connection([event([{"text": "Azul."}])], research) as (api, _, _):
            _ = [
                x async for x in api.stream("Qual era a cor?", conversation_id="b" * 32)
            ]
        research.reset_conversation.assert_not_awaited()
