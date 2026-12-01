"""Exercise Exa search with synthetic credentials, responses and transport failures."""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from xupon.adapters.research.ddgs.client import DdgsSearch
from xupon.adapters.research.exa.client import ExaSearch
from xupon.bootstrap.regional import load_settings
from xupon.bootstrap.tools import _search_engines
from xupon.conversation.tool_prompts import research_summary
from xupon.features.research.direct import DirectResearch
from xupon.features.research.errors import ResearchError
from xupon.storage import configuration
from xupon.storage.provider_details import failure_response


class ExaSearchTests(unittest.IsolatedAsyncioTestCase):
    """Cover the public search wire format, cascade behavior and sanitized diagnostics."""

    async def test_configured_exa_model_reaches_search(self) -> None:
        """Given Exa configured with a supported search mode,
        When the worker searches with Exa in either cascade position,
        Then its request uses the configured type and allows time for the deep modes.

        Source: docs/guides/providers.md#exa
        """
        self.enterContext(patch.dict(os.environ, EXA_API_KEY="fixture-exa-key"))
        row = {"title": "Source", "url": "https://example.org", "highlights": ["Fact."]}
        for model in (
            "auto",
            "deep",
            "deep-reasoning",
            "deep-lite",
            "instant",
            "fast",
            "lite",
        ):
            with self.subTest(model=model):
                names = ["ddgs", "exa"] if model == "auto" else ["exa", "ddgs"]
                research = _search_engines({"engines": names, "exa_model": model})
                transport = AsyncMock(
                    return_value=httpx.Response(200, json={"results": [row]})
                )
                with (
                    patch.object(
                        httpx.AsyncHTTPTransport, "handle_async_request", transport
                    ),
                    patch.object(
                        DdgsSearch, "search", side_effect=ResearchError("unavailable")
                    ),
                ):
                    await research.search("public")
                request = transport.await_args.args[0]
                self.assertEqual(json.loads(request.content)["type"], model)
                if model in ("deep", "deep-reasoning"):
                    typical = 15 if model == "deep" else 40
                    self.assertGreater(request.extensions["timeout"]["read"], typical)

    async def test_exa_lite_returns_citable_highlights(self) -> None:
        """Given a saved Exa key and a speech locale with or without a country,
        When a lookup returns duplicate pages, private URLs and multiple highlights,
        Then one Lite request sends the public query and optional country and returns distinct cited evidence.

        Source: docs/guides/providers.md#exa
        """
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "key"
        path.write_text("fixture-file-key\n")
        self.enterContext(patch.object(configuration, "EXA_API_KEY_FILE", path))
        self.enterContext(patch.dict(os.environ, EXA_API_KEY=""))
        query = "Public fixture question"
        row = {
            "title": "Public source",
            "url": "https://example.org",
            "highlights": ["First fact.", "Second fact."],
        }
        rows = [
            dict(row, url="http://127.0.0.1/"),
            dict(row, highlights=[None]),
            row,
            row,
        ]
        for language, country in (("pt-BR", "BR"), ("en", None)):
            with self.subTest(language=language):
                handler = AsyncMock(
                    return_value=httpx.Response(200, json={"results": rows})
                )
                engine = ExaSearch(transport=httpx.MockTransport(handler))
                settings = load_settings(
                    env={"XUPON_SPEECH_LANGUAGE": language}, values={}
                )
                with patch(
                    "xupon.adapters.research.exa.client.regional", return_value=settings
                ):
                    result = await engine.search(query)
                handler.assert_awaited_once()
                request = handler.await_args.args[0]
                self.assertEqual(
                    (request.method, str(request.url)),
                    ("POST", "https://api.exa.ai/search"),
                )
                self.assertEqual(request.headers["x-api-key"], "fixture-file-key")
                expected = {
                    "query": query,
                    "type": "lite",
                    "numResults": 10,
                    "contents": {"highlights": True},
                }
                if country:
                    expected["userLocation"] = country
                self.assertEqual(json.loads(request.content), expected)
                self.assertEqual(
                    result["sources"],
                    [{"title": "Public source", "url": "https://example.org"}],
                )
                self.assertEqual(
                    result["text"], "Public source\nFirst fact. Second fact."
                )
                self.assertEqual(result["engine"], "Exa")
                self.assertIn("Exa", research_summary(result))

    async def test_exa_failures_keep_redacted_evidence(self) -> None:
        """Given rejected credentials, exhausted credits, a malformed response or empty results,
        When Exa cannot supply usable sources,
        Then the cascade receives a safe research error and diagnostics retain the sanitized provider response.

        Source: docs/engineering/providers.md#provider-failure-diagnostics
        """
        self.enterContext(patch.dict(os.environ, EXA_API_KEY="fixture-exa-key"))
        for status, body, expected in (
            (
                401,
                '{"error":"rejected fixture-exa-key"}',
                {"error": "rejected [REDACTED]"},
            ),
            (402, "no credits", "no credits"),
            (429, "", None),
            (200, "invalid JSON", "invalid JSON"),
            (200, '{"error":"invalid request"}', {"error": "invalid request"}),
            (200, '{"results":[]}', {"results": []}),
        ):
            with self.subTest(status=status, body=body):
                handler = AsyncMock(return_value=httpx.Response(status, text=body))
                with self.assertRaises(ResearchError) as caught:
                    await ExaSearch(transport=httpx.MockTransport(handler)).search(
                        "public"
                    )
                details = failure_response(caught.exception)
                assert details is not None
                self.assertEqual(details["http_status"], status)
                self.assertEqual(details.get("body"), expected)
                self.assertTrue(details["reason"])
                self.assertNotIn("fixture-exa-key", str(caught.exception))

    async def test_missing_exa_key_uses_next_engine(self) -> None:
        """Given Exa as primary with no saved or exported key and DDGS as backup,
        When the worker searches,
        Then it skips the Exa network request and returns the backup result.

        Source: docs/guides/providers.md#exa
        """
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "missing"
        self.enterContext(patch.object(configuration, "EXA_API_KEY_FILE", path))
        self.enterContext(patch.dict(os.environ, EXA_API_KEY=""))
        chain = _search_engines({"engines": ["exa", "ddgs"]})
        backup = {"engine": "DDGS"}
        with (
            patch("httpx.AsyncClient", side_effect=AssertionError),
            patch.object(DdgsSearch, "search", return_value=backup) as second,
        ):
            result = await chain.search("public")
        self.assertEqual(result, backup)
        second.assert_awaited_once_with("public")

    async def test_cancelled_exa_lookup_does_not_run_backup(self) -> None:
        """Given an Exa request in flight and a configured backup,
        When the turn is cancelled,
        Then cancellation reaches the transport and the next engine stays idle.

        Source: docs/guides/providers.md#exa
        """
        self.enterContext(patch.dict(os.environ, EXA_API_KEY="fixture-exa-key"))
        started = asyncio.Event()

        async def wait_for_cancel(request: httpx.Request) -> httpx.Response:
            """Block the synthetic request until the caller cancels the turn."""
            started.set()
            return await asyncio.Future[httpx.Response]()

        chain = DirectResearch(
            [ExaSearch(transport=httpx.MockTransport(wait_for_cancel)), DdgsSearch()]
        )
        with patch.object(DdgsSearch, "search") as backup:
            task = asyncio.create_task(chain.search("public"))
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            backup.assert_not_awaited()
