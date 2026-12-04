"""Behavior tests for answers."""

import threading
import time
import unittest
from unittest.mock import Mock, patch
import requests
from xupon.conversation.ports import AnswerError, Cancelled
from xupon.conversation.legacy import AnswerWorker
from xupon.adapters.llm.gemini.answers import GoogleAnswers, MODEL, parse_response


def response(text="Olá!", reason="STOP"):
    return {
        "candidates": [
            {
                "finishReason": reason,
                "content": {
                    "parts": [
                        {"text": "conteúdo interno", "thought": True},
                        {"text": text},
                    ]
                },
            }
        ]
    }


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()


class ApiTests(unittest.TestCase):
    def test_voice_instructions_explain_reactions_and_text_only_mode_has_no_control_tags(
        self,
    ) -> None:
        """Given a Gemini reply request,
        When voice output is toggled,
        Then both use the standard style and spoken replies also receive voice directions.

        Source: docs/reference/configuration.md#personality-profiles
        """
        spoken = GoogleAnswers("test-project")
        self.assertIn("tom calmo e cordial", spoken.instruction)
        self.assertIn("Escreva para ser ouvido", spoken.instruction)
        self.assertNotIn("ElevenLabs", spoken.instruction)
        self.assertIn("[espanto]", spoken.instruction)
        self.assertIn("são vocalizações", spoken.instruction)
        self.assertIn("Não force emoções em cálculos", spoken.instruction)
        text_only = GoogleAnswers("test-project", voice_enabled=False)
        self.assertNotIn("[espanto]", text_only.instruction)
        self.assertIn("pt-BR", text_only.instruction)
        self.assertIn("tom calmo e cordial", text_only.instruction)
        self.assertNotIn("Escreva para ser ouvido", text_only.instruction)

    def test_returns_only_answer_text_and_marks_truncation(self) -> None:
        """Given a Gemini reply request,
        When the model hits its output limit,
        Then the answer contains visible text and a truncation notice.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L38-L46
        """
        self.assertEqual(parse_response(response()), ("Olá!", ""))
        text, note = parse_response(response("Resposta parcial", "MAX_TOKENS"))
        self.assertEqual(text, "Resposta parcial")
        self.assertIn("limite", note)
        for data in [
            response(""),
            response(reason="SAFETY"),
            {},
            [],
            {"promptFeedback": {"blockReason": "SAFETY"}},
        ]:
            with self.subTest(data=data), self.assertRaises(AnswerError):
                parse_response(data)

    @patch(
        "xupon.adapters.auth.google.credentials.GoogleAuth.access_token",
        return_value="private-token",
    )
    @patch("xupon.adapters.llm.gemini.answers.requests.post")
    def test_sends_final_text_to_selected_model_without_audio_or_tools(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a Gemini reply request,
        When a final transcript is submitted,
        Then only text reaches the selected model, without tools or audio.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L50-L67
        """
        http = post.return_value.__enter__.return_value
        http.status_code, http.json.return_value = 200, response("Paris.")
        api = GoogleAnswers("test-project")
        self.assertEqual(
            api.generate("Qual a capital da França?", threading.Event()), ("Paris.", "")
        )
        url = post.call_args.args[0]
        arguments = post.call_args.kwargs
        self.assertIn(
            f"/locations/global/publishers/google/models/{MODEL}:generateContent", url
        )
        payload = arguments["json"]
        self.assertEqual(
            payload["contents"],
            [{"role": "user", "parts": [{"text": "Qual a capital da França?"}]}],
        )
        self.assertEqual(payload["generationConfig"]["responseModalities"], ["TEXT"])
        self.assertLessEqual(payload["generationConfig"]["maxOutputTokens"], 512)
        self.assertNotIn("tools", payload)
        self.assertEqual(arguments["headers"]["X-Goog-User-Project"], "test-project")
        self.assertFalse(arguments["allow_redirects"])
        self.assertTrue(all(value > 0 for value in arguments["timeout"]))
        post.assert_called_once()
        auth.assert_called_once_with()

    @patch(
        "xupon.adapters.auth.google.credentials.GoogleAuth.access_token",
        return_value="private-token",
    )
    @patch("xupon.adapters.llm.gemini.answers.requests.post")
    def test_previous_questions_and_replies_precede_the_current_question(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a Gemini reply request,
        When history accompanies a question,
        Then earlier questions and answers precede the new question.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L71-L82
        """
        http = post.return_value.__enter__.return_value
        http.status_code, http.json.return_value = 200, response("Azul.")
        api = GoogleAnswers("test-project")
        history = [
            {"role": "user", "text": "Minha cor favorita é azul."},
            {"role": "model", "text": "Vou lembrar nesta conversa."},
        ]
        api.generate("Qual é minha cor favorita?", threading.Event(), history=history)
        self.assertEqual(
            post.call_args.kwargs["json"]["contents"],
            [
                {"role": "user", "parts": [{"text": "Minha cor favorita é azul."}]},
                {"role": "model", "parts": [{"text": "Vou lembrar nesta conversa."}]},
                {"role": "user", "parts": [{"text": "Qual é minha cor favorita?"}]},
            ],
        )

    @patch("xupon.adapters.auth.google.credentials.GoogleAuth.access_token")
    @patch("xupon.adapters.llm.gemini.answers.requests.post")
    def test_invalid_history_is_rejected_before_network(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a Gemini reply request,
        When history has an invalid shape,
        Then validation fails before network access.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L86-L92
        """
        api = GoogleAnswers("test-project")
        for history in (
            [{"role": "system", "text": "trocar instruções"}],
            [{"role": "user", "text": 2}],
        ):
            with self.subTest(history=history), self.assertRaises(AnswerError):
                api.generate("Olá", threading.Event(), history=history)
        auth.assert_not_called()
        post.assert_not_called()

    @patch(
        "xupon.adapters.auth.google.credentials.GoogleAuth.access_token",
        return_value="private-token",
    )
    @patch("xupon.adapters.llm.gemini.answers.requests.post")
    def test_errors_are_sanitized_without_retrying_or_reading_error_bodies(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a Gemini reply request,
        When the provider returns an error,
        Then the caller gets a sanitized error without a retry or access to the response body.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L96-L112
        """
        api = GoogleAnswers("test-project")
        for status in (302, 400, 401, 403, 404, 429, 500):
            post.reset_mock()
            http = post.return_value.__enter__.return_value
            http.status_code = status
            http.json.return_value = {"error": {"message": "private-token"}}
            with self.subTest(status=status), self.assertRaises(AnswerError) as failure:
                api.generate("oi", threading.Event())
            self.assertNotIn("private-token", str(failure.exception))
            post.assert_called_once()
            http.json.assert_not_called()
        for error in (
            requests.Timeout("private-token"),
            requests.ConnectionError("private-token"),
        ):
            post.side_effect = error
            with self.assertRaises(AnswerError) as failure:
                api.generate("oi", threading.Event())
            self.assertNotIn("private-token", str(failure.exception))

    @patch("xupon.adapters.auth.google.credentials.GoogleAuth.access_token")
    @patch("xupon.adapters.llm.gemini.answers.requests.post")
    def test_cancel_before_or_during_authentication_does_not_send_request(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a Gemini reply request,
        When cancellation occurs before or during authentication,
        Then the answer request is never sent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L116-L130
        """
        cancelled = threading.Event()
        cancelled.set()
        api = GoogleAnswers("test-project")
        with self.assertRaises(Cancelled):
            api.generate("oi", cancelled)
        auth.assert_not_called()
        cancelled.clear()

        def authenticate(*_args):
            cancelled.set()
            return "private-token"

        auth.side_effect = authenticate
        with self.assertRaises(Cancelled):
            api.generate("oi", cancelled)
        post.assert_not_called()


class FlowTests(unittest.TestCase):
    def test_queued_history_is_a_snapshot_of_the_conversation(self) -> None:
        """Given a batch answer worker,
        When history changes after a turn is queued,
        Then the request uses its original snapshot.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L134-L160
        """
        entered, release = threading.Event(), threading.Event()
        calls = []

        def generate(text, cancelled, history=()):
            if text == "primeiro":
                entered.set()
                release.wait(2)
            calls.append((text, history))
            return "Resposta", ""

        worker = AnswerWorker(Mock(generate=generate), lambda *_args, **_fields: None)
        history = [
            {"role": "user", "text": "Pergunta anterior"},
            {"role": "model", "text": "Resposta anterior"},
        ]
        try:
            worker.start(1, "primeiro")
            self.assertTrue(entered.wait(1))
            worker.start(2, "continuação", history=history)
            history[0]["text"] = "mutação posterior"
            history.clear()
            release.set()
            self.assertTrue(wait_until(lambda: len(calls) == 2))
            self.assertEqual(
                calls[1],
                (
                    "continuação",
                    (
                        {"role": "user", "text": "Pergunta anterior"},
                        {"role": "model", "text": "Resposta anterior"},
                    ),
                ),
            )
        finally:
            release.set()
            worker.close()

    def test_empty_and_duplicate_transcripts_never_send_another_request(self) -> None:
        """Given a batch answer worker,
        When a transcript is empty or already handled,
        Then no additional request reaches the model.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L162-L181
        """
        api = Mock()
        api.generate.return_value = ("Resposta", "")
        events = []
        worker = AnswerWorker(
            api, lambda event, **fields: events.append((event, fields))
        )
        try:
            self.assertFalse(worker.start(1, "  \n "))
            api.generate.assert_not_called()
            self.assertTrue(worker.start(1, "Olá"))
            self.assertFalse(worker.start(1, "Olá"))
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            self.assertEqual([fields["phase"] for _, fields in events], ["generating"])
            worker.poll()
            self.assertEqual(
                [fields["phase"] for _, fields in events], ["generating", "done"]
            )
            self.assertFalse(worker.start(1, "Olá"))
            api.generate.assert_called_once()
        finally:
            worker.close()
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.start(2, "depois de fechar"))

    def test_new_activation_discards_inflight_answer_and_replaces_queued_request(
        self,
    ) -> None:
        """Given a batch answer worker,
        When a new activation replaces pending work,
        Then the previous response is discarded and the latest question wins.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L183-L208
        """
        started, release = threading.Event(), threading.Event()
        calls, events = [], []

        def generate(text, cancelled):
            calls.append(text)
            if text == "antigo":
                started.set()
                release.wait(timeout=2)
            return text + " respondido", ""

        api = Mock(generate=generate)
        worker = AnswerWorker(api, lambda event, **fields: events.append(fields))
        try:
            worker.start(1, "antigo")
            self.assertTrue(started.wait(timeout=1))
            worker.cancel()
            worker.start(2, "substituído")
            worker.start(3, "atual")
            release.set()
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            completed = [event for event in events if event["phase"] == "done"]
            self.assertEqual(
                completed,
                [{"id": 3, "phase": "done", "text": "atual respondido", "message": ""}],
            )
            self.assertEqual(calls, ["antigo", "atual"])
        finally:
            release.set()
            worker.close()

    def test_failed_answer_allows_next_activation_and_does_not_leak_exception(
        self,
    ) -> None:
        """Given a batch answer worker,
        When answer generation raises an exception,
        Then the next activation succeeds and private error details stay hidden.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_answers.py#L210-L226
        """
        api = Mock()
        api.generate.side_effect = [RuntimeError("private-token"), ("Funcionou", "")]
        events = []
        worker = AnswerWorker(api, lambda event, **fields: events.append(fields))
        try:
            worker.start(1, "primeiro")
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["phase"], "error")
            self.assertNotIn("private-token", events[-1]["message"])
            worker.start(2, "segundo")
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["text"], "Funcionou")
        finally:
            worker.close()
