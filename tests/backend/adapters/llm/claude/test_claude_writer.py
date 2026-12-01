"""Verify visible Claude text and failure boundaries with synthetic Messages events."""

import json
import unittest
from unittest.mock import patch

import httpx

from xupon.adapters.llm.claude.text import ClaudeTextWriter
from xupon.conversation.ports import AnswerError
from xupon.storage.provider_details import failure_response


def stream(*events):
    """Encode synthetic Messages server-sent events."""
    return httpx.Response(
        200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events)
    )


class ClaudeWriterTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_streams_only_visible_text_and_counts_tokens(self):
        """Given tool evidence and authorized history,
        When a Messages stream interleaves hidden thinking with text deltas,
        Then the writer emits only visible text and retains input and output usage.

        Source: docs/guides/providers.md#claude
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"))

        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(body["model"], "fixture-writer")
            self.assertTrue(body["stream"])
            self.assertEqual(
                body["messages"][0], {"role": "assistant", "content": "Welcome"}
            )
            self.assertEqual(
                json.loads(body["messages"][-1]["content"])["tool_result"],
                {"station": "Vale"},
            )
            self.assertNotIn("tools", body)
            return stream(
                {
                    "type": "message_start",
                    "message": {"usage": {"input_tokens": 8, "output_tokens": 1}},
                },
                {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "private"},
                },
                {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "Aster "},
                },
                {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "Vale"},
                },
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn"},
                    "usage": {"output_tokens": 4},
                },
                {"type": "message_stop"},
            )

        writer = ClaudeTextWriter(
            "fixture-writer", transport=httpx.MockTransport(respond)
        )
        self.addAsyncCleanup(writer.aclose)
        self.assertEqual(
            [
                part
                async for part in writer.write(
                    "Station?",
                    [{"role": "model", "text": "Welcome"}],
                    {"station": "Vale"},
                )
            ],
            ["Aster ", "Vale"],
        )
        self.assertEqual(
            writer.last_usage, {"promptTokenCount": 8, "candidatesTokenCount": 4}
        )

    async def test_claude_truncated_and_error_streams_preserve_failure(self):
        """Given a premature stop, incomplete stream or an in-band provider error,
        When the Claude writer reads the response,
        Then the operation fails with diagnostics and echoed credentials are masked.

        Source: docs/guides/providers.md#claude
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="synthetic-token"))
        for response, reason in (
            (stream({"type": "message_stop"}), "empty_or_incomplete"),
            (stream({"type": "ping"}), "incomplete_stream"),
            (
                stream(
                    {"type": "error", "error": {"message": "rejected synthetic-token"}}
                ),
                "provider_error",
            ),
            (httpx.Response(401, text="rejected synthetic-token"), "auth"),
        ):
            with self.subTest(reason=reason):
                writer = ClaudeTextWriter(
                    transport=httpx.MockTransport(lambda _: response)
                )
                self.addAsyncCleanup(writer.aclose)
                with self.assertRaises(AnswerError) as caught:
                    _ = [part async for part in writer.write("Hello", ())]
                diagnostic = failure_response(caught.exception)
                self.assertEqual(diagnostic["reason"], reason)
                self.assertNotIn("synthetic-token", str(diagnostic))
