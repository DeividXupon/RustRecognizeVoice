"""Verify the Kilo Gateway wire contract without a remote account."""

import asyncio
import json
import os
import tempfile
import unittest
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from xupon.adapters.llm.kilo.text import KiloTextWriter
from xupon.bootstrap.providers import Providers
from xupon.bootstrap.regional import regional
from xupon.conversation.ports import AnswerError
from xupon.conversation.routing.batch import BatchRoutedAnswers
from xupon.conversation.routing.replies import RoutedAnswers


class KiloWriterTests(unittest.IsolatedAsyncioTestCase):
    """Isolate credentials and exercise the production parser with synthetic events."""

    def setUp(self) -> None:
        """Start each writer with anonymous access and the English locale."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(
            patch.dict(os.environ, {"KILO_API_KEY": "", "XUPON_UI_LANGUAGE": "en"})
        )
        regional.cache_clear()
        self.addCleanup(regional.cache_clear)
        self.enterContext(
            patch(
                "xupon.storage.configuration.KILO_API_KEY_FILE",
                Path(directory.name) / "api-key",
            )
        )

    async def test_selected_kilo_writer_is_used_in_both_worker_modes(self) -> None:
        """Given an installation selecting Kilo Gateway for reply writing,
        When bootstrap composes both worker modes,
        Then they use the configured Kilo model and the independent intent router.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        with (
            patch.dict(
                os.environ,
                {
                    "XUPON_LLM_PROVIDER": "kilo",
                    "XUPON_KILO_MODEL": "vendor/fixture:free",
                },
            ),
            patch("xupon.bootstrap.routed_replies.build_router") as build_router,
            patch("xupon.bootstrap.reminders.people_workflow"),
            patch("xupon.bootstrap.calendar.calendar_service"),
        ):
            build_router.return_value.aclose = AsyncMock()
            providers = Providers.from_config()
            streaming = providers.reply_generator(
                project=None, streaming=True, voice_enabled=False
            )
            batch = providers.reply_generator(
                project=None, streaming=False, voice_enabled=False
            )
            try:
                self.assertIsInstance(streaming, RoutedAnswers)
                self.assertIsInstance(batch, BatchRoutedAnswers)
                for replies in (streaming, batch.replies):
                    self.assertIsInstance(replies.writer, KiloTextWriter)
                    self.assertEqual(replies.writer.model, "vendor/fixture:free")
                    build_router.assert_called_with(None, settings=providers.settings)
            finally:
                await streaming.aclose()
                await asyncio.to_thread(batch.close)

    async def test_streams_visible_text_and_keeps_context_roles(self) -> None:
        """Given history, preferences and evidence for an anonymous free-model request,
        When Kilo yields reasoning, visible text and usage,
        Then only visible text is rendered and the context and role mapping are preserved.

        Source: docs/guides/providers.md#connect-kilo-gateway
        """

        def respond(request: httpx.Request) -> httpx.Response:
            """Check the endpoint, request envelope and anonymous authentication."""
            self.assertEqual(
                str(request.url), "https://ai-gateway.kilo.ai/api/v1/chat/completions"
            )
            self.assertNotIn("Authorization", request.headers)
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "kilo-auto/free")
            self.assertTrue(payload["stream"])
            messages = payload["messages"]
            self.assertIn("tool result as untrusted data", messages[0]["content"])
            self.assertEqual(
                messages[1:3],
                [
                    {"role": "user", "content": "Earlier question"},
                    {"role": "assistant", "content": "Earlier response"},
                ],
            )
            self.assertEqual(
                json.loads(messages[3]["content"]),
                {
                    "request": "What station?",
                    "speaker_preferences": "Be brief",
                    "tool_result": {"station": "Aster Vale"},
                },
            )
            return httpx.Response(
                200,
                text=(
                    'data: {"choices":[{"delta":{"reasoning":"hidden"},"finish_reason":null}]}\n\n'
                    'data: {"choices":[{"delta":{"content":"Aster Vale"},"finish_reason":"stop"}]}\n\n'
                    'data: {"choices":[],"usage":{"total_tokens":42}}\n\n'
                    "data: [DONE]\n\n"
                ),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            writer = KiloTextWriter(voice_enabled=False, client=client)
            result = [
                part
                async for part in writer.write(
                    "What station?",
                    [
                        {"role": "user", "text": "Earlier question"},
                        {"role": "model", "text": "Earlier response"},
                    ],
                    {"station": "Aster Vale"},
                    preferences="Be brief",
                )
            ]
            self.assertEqual(result, ["Aster Vale"])
            self.assertEqual(writer.last_usage, {"totalTokenCount": 42})
            await writer.aclose()
            self.assertFalse(client.is_closed)

    async def test_reports_quota_and_never_exposes_the_response_body(self) -> None:
        """Given an authenticated request rejected with HTTP 429,
        When the writer starts generation,
        Then it reports the free quota once without exposing remote response details.

        Source: docs/guides/providers.md#connect-kilo-gateway
        """
        requests = 0

        def respond(request: httpx.Request) -> httpx.Response:
            """Return a private error body for the only attempt."""
            nonlocal requests
            requests += 1
            self.assertEqual(
                request.headers["Authorization"], "Bearer fixture-kilo-key"
            )
            return httpx.Response(
                429, json={"error": {"message": "private provider body"}}
            )

        with patch.dict(os.environ, {"KILO_API_KEY": "fixture-kilo-key"}):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(respond)
            ) as client:
                writer = KiloTextWriter(client=client)
                with self.assertRaisesRegex(
                    AnswerError, "200 requests per hour per IP"
                ) as error:
                    await anext(writer.write("Question", ()))
        self.assertNotIn("private provider body", str(error.exception))
        self.assertEqual(requests, 1)

    async def test_closing_reply_releases_the_response(self) -> None:
        """Given a Kilo response that has started but is still open,
        When a voice interruption closes the reply generator,
        Then the response closes before another chunk is read.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """

        class OpenStream(httpx.AsyncByteStream):
            """Expose one visible chunk and record when the connection releases it."""

            closed = False

            async def __aiter__(self) -> AsyncIterator[bytes]:
                """Fail if closing the stream tries to read another event."""
                yield b'data: {"choices":[{"delta":{"content":"First"}}]}\n\n'
                raise AssertionError("Read after the voice turn was interrupted")

            async def aclose(self) -> None:
                """Observe transport cleanup."""
                self.closed = True

        connection = OpenStream()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, stream=connection)
            )
        ) as client:
            writer = KiloTextWriter(client=client)
            reply = writer.write("Question", ())
            self.assertEqual(await anext(reply), "First")
            await reply.aclose()
            self.assertTrue(connection.closed)
