"""Behavior tests for streaming."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock
import httpx
from xupon.conversation.ports import AnswerError
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers, sse_data
from tests.support.streams import fragments, BytesStream, event


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    async def test_sse_utf8_crlf_multiline_comments_and_eof_are_incremental(
        self,
    ) -> None:
        """Given an incremental Gemini response stream,
        When UTF-8, comments, CRLF and multiline SSE span chunks,
        Then events decode incrementally through end of input.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L49-L52
        """
        raw = ': keepalive\r\ndata: {"text":\r\ndata: "ação"}\r\n\r\ndata: fim'.encode()
        result = [
            item async for item in sse_data(fragments(bytes([byte]) for byte in raw))
        ]
        self.assertEqual(result, ['{"text":\n"ação"}', "fim"])

    async def test_stream_preserves_history_tags_usage_and_ignores_thoughts(
        self,
    ) -> None:
        """Given an incremental Gemini response stream,
        When the model returns thoughts, reaction tags and usage,
        Then visible output preserves the tags and context while omitting thoughts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L54-L72
        """
        requests = []
        body = event("[encantado] Olá ") + event(
            "ação.", "STOP", usageMetadata={"totalTokenCount": 12, "secret": "never"}
        )
        stream = BytesStream([body[i : i + 1] for i in range(len(body))])

        async def handler(request):
            requests.append(request)
            return httpx.Response(200, stream=stream)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers(
                "xupon-test-project",
                auth=Mock(token=AsyncMock(return_value="private")),
                client=client,
            )
            history = [
                {"role": "user", "text": "Olá"},
                {"role": "model", "text": "Oi."},
            ]
            chunks = [item async for item in api.stream("Continue.", history)]
        self.assertEqual(chunks, ["[encantado] Olá ", "ação."])
        self.assertEqual(api.last_usage, {"totalTokenCount": 12})
        self.assertEqual(api.last_finish_reason, "STOP")
        self.assertTrue(stream.closed)
        self.assertIn("streamGenerateContent?alt=sse", str(requests[0].url))
        contents = json.loads(requests[0].content)["contents"]
        self.assertEqual([x["role"] for x in contents], ["user", "model", "user"])
        self.assertEqual(contents[-1]["parts"][0]["text"], "Continue.")

    async def test_failure_before_decision_does_not_publish_provisional_text_or_retry(
        self,
    ) -> None:
        """Given an incremental Gemini response stream,
        When the provider fails before a decision,
        Then provisional text is withheld and the request is not retried.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L74-L85
        """
        for tail in (b"", b"data: {broken}\n\n", event(None, "SAFETY")):
            calls = []

            async def handler(request):
                calls.append(request)
                return httpx.Response(200, stream=BytesStream([event("Parte. "), tail]))

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                api = GoogleStreamingAnswers(
                    "xupon-test-project",
                    auth=Mock(token=AsyncMock(return_value="private")),
                    client=client,
                )
                generator = api.stream("Pergunta.")
                with self.assertRaises(AnswerError):
                    await anext(generator)
            self.assertEqual(len(calls), 1)

    async def test_cancel_closes_http_while_read_is_waiting(self) -> None:
        """Given an incremental Gemini response stream,
        When cancellation occurs while reading HTTP,
        Then the outstanding transport closes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L87-L98
        """
        body = BytesStream([event("Começou.")], asyncio.Event())
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
        ) as client:
            api = GoogleStreamingAnswers(
                "xupon-test-project",
                auth=Mock(token=AsyncMock(return_value="private")),
                client=client,
            )
            generator = api.stream("Pergunta.")
            task = asyncio.create_task(anext(generator))
            await asyncio.wait_for(body.waiting.wait(), 1)
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(body.closed)

    async def test_http_error_bodies_are_not_logged_or_exposed(self) -> None:
        """Given an incremental Gemini response stream,
        When the server returns an HTTP error body,
        Then private response data does not enter diagnostics.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L100-L105
        """
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(403, text="private-token")
            )
        ) as client:
            api = GoogleStreamingAnswers(
                "xupon-test-project",
                auth=Mock(token=AsyncMock(return_value="private-token")),
                client=client,
            )
            with self.assertRaises(AnswerError) as error:
                _ = [item async for item in api.stream("Pergunta.")]
            self.assertNotIn("private-token", str(error.exception))
