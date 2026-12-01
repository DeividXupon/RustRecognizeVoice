"""Exercise Responses streaming through the reply writer and fallback boundary."""

import json
import unittest
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.llm.openai.text import OpenAITextWriter
from xupon.conversation.ports import AnswerError
from xupon.conversation.routing.cascade import WriterCascade
from xupon.storage.provider_details import failure_response


def events(*records):
    """Return each synthetic record using the provider's SSE framing."""
    return httpx.Response(
        200, text="".join(f"data: {json.dumps(record)}\n\n" for record in records)
    )


class OpenAIWriterTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_streams_stateless_visible_text(self):
        """Given authorized history, preferences and tool evidence,
        When the writer receives visible text and a completed response,
        Then it streams the deltas in order and retains the numeric usage.

        Source: docs/guides/providers.md#openai
        """

        def respond(request):
            self.assertEqual(request.url.path, "/v1/responses")
            self.assertEqual(request.headers["authorization"], "Bearer fixture-key")
            body = json.loads(request.content)
            self.assertFalse(body["store"])
            self.assertTrue(body["stream"])
            self.assertEqual(body["model"], "fixture-writer")
            self.assertEqual(
                body["input"][0], {"role": "assistant", "content": "Hello"}
            )
            self.assertEqual(
                json.loads(body["input"][-1]["content"])["tool_result"],
                {"station": "Vale"},
            )
            return events(
                {"type": "response.reasoning_summary_text.delta", "delta": "internal"},
                {"type": "response.output_text.delta", "delta": "Aster "},
                {"type": "response.output_text.delta", "delta": "Vale"},
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 4,
                            "output_tokens": 2,
                            "total_tokens": 6,
                        },
                    },
                },
            )

        writer = OpenAITextWriter(
            "fixture-writer", transport=httpx.MockTransport(respond)
        )
        self.addAsyncCleanup(writer.aclose)
        with patch.dict("os.environ", OPENAI_API_KEY="fixture-key"):
            parts = [
                part
                async for part in writer.write(
                    "Station?",
                    [{"role": "model", "text": "Hello"}],
                    {"station": "Vale"},
                    preferences="Brief",
                )
            ]
        self.assertEqual(parts, ["Aster ", "Vale"])
        self.assertEqual(
            writer.last_usage,
            {"promptTokenCount": 4, "candidatesTokenCount": 2, "totalTokenCount": 6},
        )

    async def test_openai_writer_cascade_stops_after_visible_output(self):
        """Given a failed OpenAI Responses stream,
        When an error occurs before or after the first visible delta,
        Then the reserve runs only before publication and the failed event masks the key.

        Source: docs/engineering/providers.md#provider-cascades
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        for delivered in (True, False):
            with self.subTest(delivered=delivered):
                delta = {"type": "response.output_text.delta", "delta": "First"}
                failed = {
                    "type": "response.failed",
                    "response": {"error": {"message": "Rejected fixture-key"}},
                }
                response = events(delta, failed) if delivered else events(failed)
                primary = OpenAITextWriter(
                    transport=httpx.MockTransport(lambda _: response)
                )

                async def reserve(*args, **kwargs):
                    yield "Reserve"

                backup = Mock(write=Mock(side_effect=reserve))
                cascade = WriterCascade(
                    {"openai": lambda: primary, "fixture": lambda: backup}, "writer"
                )
                self.addAsyncCleanup(primary.aclose)
                stream = cascade.write("Question", ())
                if delivered:
                    self.assertEqual(await anext(stream), "First")
                    with self.assertRaises(AnswerError) as failure:
                        await anext(stream)
                    detail = failure_response(failure.exception)["body"]
                    self.assertEqual(
                        detail["response"]["error"]["message"], "Rejected [REDACTED]"
                    )
                    backup.write.assert_not_called()
                else:
                    self.assertEqual([part async for part in stream], ["Reserve"])
                    backup.write.assert_called_once()
