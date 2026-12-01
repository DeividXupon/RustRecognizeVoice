"""Verify Claude hosted web search and fallback with synthetic public sources."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from xupon.adapters.research.claude.client import ClaudeWebSearch
from xupon.bootstrap.regional import load_settings
from xupon.features.research.direct import DirectResearch


class ClaudeSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_search_requires_public_citations_from_hosted_results(self):
        """Given a public query, a Brazilian speech locale and a backup engine,
        When Claude returns a cited result, an invented URL, a private source or an error,
        Then only matching public evidence succeeds and all other cases reach the backup.

        Source: docs/guides/providers.md#claude
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"))
        locale = load_settings(env={"XUPON_SPEECH_LANGUAGE": "pt-BR"}, values={})
        self.enterContext(
            patch("xupon.adapters.research.claude.client.regional", return_value=locale)
        )
        public = "https://example.org/page"
        private = "http://127.0.0.1"
        for result, cited, reason in (
            (public, public, "end_turn"),
            (public, public, "pause_turn"),
            (public, public + "/invented", "end_turn"),
            (private, private, "end_turn"),
            (None, public, "end_turn"),
        ):
            with self.subTest(result=result, cited=cited, reason=reason):

                def respond(request):
                    body = json.loads(request.content)
                    self.assertEqual(body["model"], "fixture-search")
                    self.assertEqual(
                        body["messages"], [{"role": "user", "content": "public query"}]
                    )
                    self.assertEqual(
                        body["tools"],
                        [
                            {
                                "name": "web_search",
                                "type": "web_search_20250305",
                                "max_uses": 1,
                                "user_location": {
                                    "type": "approximate",
                                    "country": "BR",
                                },
                            }
                        ],
                    )
                    results = (
                        [
                            {
                                "type": "web_search_result",
                                "url": result,
                                "title": "Source",
                            }
                        ]
                        if result
                        else {
                            "type": "web_search_tool_result_error",
                            "error_code": "unavailable",
                        }
                    )
                    return httpx.Response(
                        200,
                        json={
                            "stop_reason": reason,
                            "content": [
                                {"type": "web_search_tool_result", "content": results},
                                {
                                    "type": "text",
                                    "text": "Claim.",
                                    "citations": [
                                        {
                                            "type": "web_search_result_location",
                                            "url": cited,
                                            "cited_text": "Source excerpt.",
                                        }
                                    ],
                                },
                            ],
                        },
                    )

                engine = ClaudeWebSearch(
                    "fixture-search", transport=httpx.MockTransport(respond)
                )
                backup = Mock(search=AsyncMock(return_value={"engine": "reserve"}))
                found = await DirectResearch([engine, backup]).search("public query")
                if result == cited == public and reason == "end_turn":
                    self.assertEqual(
                        found["sources"], [{"url": public, "title": "Source"}]
                    )
                    self.assertIn("Source excerpt.", found["text"])
                    backup.search.assert_not_awaited()
                else:
                    self.assertEqual(found, {"engine": "reserve"})
                    backup.search.assert_awaited_once_with("public query")
