"""Behavior tests for opencode research."""

import asyncio
import json
import unittest
from unittest.mock import Mock, patch
import httpx
from xupon.adapters.research.opencode.client import (
    OpenCodeResearch,
    ResearchError,
    load_settings,
    permissions,
)


from tests.support.research_service import result_message, tool_messages


class ResearchRequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = OpenCodeResearch({**load_settings(), "enabled": True})
        # Check a single provider attempt here. The free fallback chain
        # and model catalog have their own cases in test_opencode_free_chain.
        self.api.settings["prefer_free"] = False
        self.api._ready.set()
        self.api._url = "http://127.0.0.1:12345"
        self.api._process = Mock()
        self.api._process.poll.return_value = None
        self.api.start = Mock(return_value=self.api)
        self.requests = []
        self.real_client = httpx.AsyncClient

    def clients(self, handler):
        transport = httpx.MockTransport(handler)
        return patch(
            "xupon.adapters.research.opencode.client.httpx.AsyncClient",
            side_effect=lambda **kw: self.real_client(transport=transport, **kw),
        )

    def respond(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/session":
            return httpx.Response(200, json={"id": "ses_test"})
        if path.endswith("/message"):
            return httpx.Response(
                200,
                json=result_message() if request.method == "POST" else tool_messages(),
            )
        return httpx.Response(200, json=True)

    async def test_search_uses_isolated_session_exact_model_and_always_cleans_up(
        self,
    ) -> None:
        """Given a synthetic research HTTP service,
        When a search completes,
        Then it uses an isolated session and the selected model, then cleans up.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L269-L280
        """
        with self.clients(self.respond):
            result = await self.api.search("Documentação Ratatui")
        self.assertIn("Ratatui", result["text"])
        create = json.loads(self.requests[0].content)
        self.assertEqual(create["permission"], permissions())
        prompt = json.loads(self.requests[1].content)
        self.assertEqual(
            prompt["model"], {"providerID": "opencode", "modelID": "glm-5.3-flash"}
        )
        self.assertEqual(
            prompt["parts"],
            [{"type": "text", "text": "Pesquise na internet: Documentação Ratatui"}],
        )
        self.assertEqual(
            [(r.method, r.url.path) for r in self.requests[-2:]],
            [("POST", "/session/ses_test/abort"), ("DELETE", "/session/ses_test")],
        )
        self.assertNotIn(self.api._password, str(self.requests[1].url))

    async def test_cancellation_aborts_and_deletes_session(self) -> None:
        """Given a synthetic research HTTP service,
        When the search is cancelled,
        Then the remote session is aborted and deleted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L282-L297
        """
        entered = asyncio.Event()

        async def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                self.requests.append(request)
                entered.set()
                await asyncio.Event().wait()
            return self.respond(request)

        with self.clients(handler):
            task = asyncio.create_task(self.api.search("Ratatui"))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(
            [r.url.path for r in self.requests[-2:]],
            ["/session/ses_test/abort", "/session/ses_test"],
        )

    async def test_http_failure_hides_response_body_and_cleans_session(self) -> None:
        """Given a synthetic research HTTP service,
        When an HTTP request fails,
        Then the body stays private and the session is cleaned up.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L299-L307
        """

        def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                return httpx.Response(401, text="secret-credential")
            return self.respond(request)

        with self.clients(handler), self.assertRaises(ResearchError) as error:
            await self.api.search("Ratatui")
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(self.requests[-1].method, "DELETE")

    async def test_disabled_missing_or_dead_service_does_not_make_requests(
        self,
    ) -> None:
        """Given a synthetic research HTTP service,
        When the service is disabled, missing or dead,
        Then no search request is sent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L309-L317
        """
        for condition in ("disabled", "issue", "dead"):
            with self.subTest(condition=condition):
                self.api.enabled = condition != "disabled"
                self.api.issue = (
                    "OpenCode não instalado" if condition == "issue" else ""
                )
                self.api._process.poll.return_value = 1 if condition == "dead" else None
                with self.clients(self.respond), self.assertRaises(ResearchError):
                    await self.api.search("Ratatui")
        self.assertEqual(self.requests, [])

    async def test_rejects_invalid_session_id_without_using_it_as_path(self) -> None:
        """Given a synthetic research HTTP service,
        When the server returns an invalid session ID,
        Then it is rejected before use in any path.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L319-L326
        """
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"id": "../../private"})

        with self.clients(handler), self.assertRaises(ResearchError):
            await self.api.search("Ratatui")
        self.assertEqual([r.url.path for r in requests], ["/session"])

    async def test_console_quota_retry_fails_promptly_and_aborts_remote_task(
        self,
    ) -> None:
        """Given a synthetic research HTTP service,
        When the console reports quota exhaustion and retry,
        Then the request fails promptly and aborts remote work.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L328-L340
        """

        async def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                await asyncio.Event().wait()
            if request.url.path == "/session/status":
                return httpx.Response(
                    200,
                    json={
                        "ses_test": {
                            "type": "retry",
                            "message": "Free usage exceeded, subscribe to Go; secret upstream details",
                        }
                    },
                )
            return self.respond(request)

        with self.clients(handler), self.assertRaises(ResearchError) as error:
            await asyncio.wait_for(self.api.search("Ratatui"), 2)
        self.assertIn("cota", str(error.exception))
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(self.requests[-1].method, "DELETE")
