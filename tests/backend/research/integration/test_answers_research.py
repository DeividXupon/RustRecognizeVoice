"""Exercise the legacy research bridge and its events with a local fake."""

import asyncio
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from xupon.conversation.ports import AnswerError, Cancelled
from xupon.conversation.legacy import AnswerWorker
from xupon.adapters.llm.gemini.answers import GoogleAnswers


def wait_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()


class ResearchWorkerTests(unittest.TestCase):
    def worker(self, generate):
        events = []
        api = Mock(supports_research=True, generate=generate)
        worker = AnswerWorker(
            api, lambda event, **fields: events.append(dict(event=event, **fields))
        )
        self.addCleanup(worker.close)
        return worker, api, events

    def test_research_done_keeps_request_active_until_final_answer(self) -> None:
        """Given a research-enabled answer worker,
        When research completes before the writer,
        Then the request remains active until its final answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L29-L61
        """
        release = threading.Event()
        entered = threading.Event()
        histories = []
        contexts = []

        def generate(
            text, cancelled, history=(), on_research=None, conversation_id=None
        ):
            histories.append(history)
            contexts.append(conversation_id)
            on_research(
                dict(event="research", phase="searching", query="Consulta pública")
            )
            on_research(
                dict(
                    event="research",
                    phase="done",
                    sources=[dict(title="Fonte", url="https://example.com")],
                )
            )
            entered.set()
            while not release.wait(0.01):
                if cancelled.is_set():
                    raise Cancelled()
            return "Resposta final.", ""

        worker, api, events = self.worker(generate)
        history = [dict(role="user", text="Pergunta anterior")]
        worker.start(1, "Pergunta atual", history, conversation_id="a" * 32)
        self.assertTrue(entered.wait(1))
        history[0]["text"] = "Alterado depois da chamada"
        worker.poll()
        self.assertEqual(worker.request_id, 1)
        self.assertEqual(
            [e["event"] for e in events], ["answer", "research", "research"]
        )
        self.assertEqual(
            [e["phase"] for e in events], ["generating", "searching", "done"]
        )
        self.assertEqual(histories, [(dict(role="user", text="Pergunta anterior"),)])
        self.assertEqual(contexts, ["a" * 32])
        release.set()
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertIsNone(worker.request_id)
        self.assertEqual(
            events[-1],
            dict(
                event="answer", id=1, phase="done", text="Resposta final.", message=""
            ),
        )
        worker.close()
        api.close.assert_called_once()

    def test_late_research_callback_keeps_original_request_id_after_new_request(
        self,
    ) -> None:
        """Given a research-enabled answer worker,
        When an older search publishes after a new request starts,
        Then its events retain the original request ID.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L63-L88
        """
        callbacks = {}
        entered = {1: threading.Event(), 2: threading.Event()}
        release = threading.Event()

        def generate(text, cancelled, history=(), on_research=None):
            request = int(text)
            callbacks[request] = on_research
            entered[request].set()
            while not release.wait(0.01):
                if cancelled.is_set():
                    raise Cancelled()
            return "Resposta " + text, ""

        worker, _, events = self.worker(generate)
        worker.start(1, "1")
        self.assertTrue(entered[1].wait(1))
        worker.start(2, "2")
        self.assertTrue(entered[2].wait(1))
        callbacks[1](dict(event="research", phase="done", query="resultado antigo"))
        callbacks[2](dict(event="research", phase="searching", query="consulta atual"))
        worker.poll()
        self.assertEqual(
            [e.get("query") for e in events if e["event"] == "research"],
            ["consulta atual"],
        )
        worker.cancel()
        callbacks[2](dict(event="research", phase="done", query="cancelado"))
        worker.poll()
        self.assertFalse(any(e.get("query") == "cancelado" for e in events))
        release.set()

    def test_queued_research_events_are_ignored_after_cancellation(self) -> None:
        """Given a research-enabled answer worker,
        When a research update is queued during cancellation,
        Then the cancelled update is discarded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L90-L102
        """
        entered = threading.Event()

        def generate(text, cancelled, history=(), on_research=None):
            on_research(
                dict(event="research", phase="searching", query="consulta antiga")
            )
            entered.set()
            cancelled.wait(1)
            raise Cancelled()

        worker, _, events = self.worker(generate)
        worker.start(1, "pergunta")
        self.assertTrue(entered.wait(1))
        worker.cancel()
        worker.poll()
        self.assertEqual(events, [dict(event="answer", id=1, phase="generating")])


class LegacyResearchBridgeTests(unittest.TestCase):
    def test_passes_history_and_reports_only_research_events_outside_final_text(
        self,
    ) -> None:
        """Given a batch client of the streaming research pipeline,
        When the provider streams progress and a final reply,
        Then the bridge forwards history, reports progress separately and returns the answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L106-L130
        """
        backend = Mock()
        stream_api = Mock(aclose=AsyncMock())
        captured = []

        async def stream(text, history, conversation_id=None):
            captured.append((text, history, conversation_id))
            yield dict(event="research", phase="searching", query="Consulta pública")
            yield dict(event="research", phase="done", sources=[])
            yield "Resposta "
            yield "final."

        stream_api.stream = stream
        history = (dict(role="user", text="contexto anterior"),)
        events = []
        with patch(
            "xupon.adapters.llm.gemini.streaming.GoogleStreamingAnswers",
            return_value=stream_api,
        ) as factory:
            api = GoogleAnswers("test-project", voice_enabled=False, research=backend)
            result = api.generate(
                "E agora?",
                threading.Event(),
                history,
                events.append,
                conversation_id="b" * 32,
            )
        self.assertEqual(result, ("Resposta final.", ""))
        self.assertEqual(captured, [("E agora?", history, "b" * 32)])
        self.assertEqual([event["phase"] for event in events], ["searching", "done"])
        factory.assert_called_once_with(
            "test-project",
            voice_enabled=False,
            research=backend,
            owns_research=False,
            play_tv=None,
            weather=None,
            calendar=None,
            people=None,
        )
        stream_api.aclose.assert_awaited_once()
        backend.close.assert_not_called()
        api.close()
        backend.close.assert_called_once()

    def test_cancel_interrupts_network_wait_and_closes_stream_without_future_events(
        self,
    ) -> None:
        """Given a batch client of the streaming research pipeline,
        When the turn is cancelled during a network wait,
        Then the stream closes and publishes no later events.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L132-L163
        """
        cancelled, entered, closed, finished = (threading.Event() for _ in range(4))
        stream_api = Mock(aclose=AsyncMock())
        events, outcomes = [], []

        async def stream(text, history):
            try:
                yield dict(
                    event="research", phase="searching", query="Consulta pública"
                )
                entered.set()
                await asyncio.Event().wait()
                yield "Não deveria chegar"
            finally:
                closed.set()

        stream_api.stream = stream
        api = GoogleAnswers("test-project", research=Mock())

        def generate():
            try:
                api.generate("Pergunta", cancelled, on_research=events.append)
            except Cancelled:
                outcomes.append("cancelled")
            finally:
                finished.set()

        with patch(
            "xupon.adapters.llm.gemini.streaming.GoogleStreamingAnswers",
            return_value=stream_api,
        ):
            thread = threading.Thread(target=generate, daemon=True)
            thread.start()
            self.assertTrue(entered.wait(1))
            cancelled.set()
            self.assertTrue(finished.wait(1))
            thread.join(1)
        self.assertTrue(closed.is_set())
        self.assertEqual(outcomes, ["cancelled"])
        self.assertEqual(len(events), 1)
        stream_api.aclose.assert_awaited_once()

    def test_research_failure_closes_stream_and_propagates_public_error(self) -> None:
        """Given a batch client of the streaming research pipeline,
        When research fails,
        Then the stream closes and the caller receives the public error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers_research.py#L165-L177
        """
        stream_api = Mock(aclose=AsyncMock())

        async def stream(text, history):
            yield dict(
                event="research", phase="error", message="Pesquisa indisponível."
            )
            raise AnswerError("Pesquisa indisponível.")

        stream_api.stream = stream
        events = []
        with patch(
            "xupon.adapters.llm.gemini.streaming.GoogleStreamingAnswers",
            return_value=stream_api,
        ):
            api = GoogleAnswers("test-project", research=Mock())
            with self.assertRaisesRegex(AnswerError, "Pesquisa indisponível"):
                api.generate("Pergunta", threading.Event(), on_research=events.append)
        self.assertEqual(events[0]["phase"], "error")
        stream_api.aclose.assert_awaited_once()
