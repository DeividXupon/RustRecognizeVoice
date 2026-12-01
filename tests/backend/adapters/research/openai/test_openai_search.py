"""Exercise grounded web research and source validation with synthetic responses."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from xupon.adapters.research.openai.client import OpenAIWebSearch
from xupon.features.research.direct import DirectResearch
from xupon.bootstrap.regional import load_settings


class OpenAISearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_search_requires_cited_web_evidence(self):
        """Given a Brazilian speech locale and an ordered backup engine,
        When OpenAI returns an annotated passage, a private URL or an ungrounded answer,
        Then the writer receives public cited evidence or the next engine's result.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        config = load_settings(env={"XUPON_SPEECH_LANGUAGE": "pt-BR"}, values={})
        self.enterContext(
            patch("xupon.adapters.research.openai.client.regional", return_value=config)
        )
        for searched, url in (
            (True, "https://example.org"),
            (True, "http://127.0.0.1"),
            (False, "https://example.org"),
        ):
            with self.subTest(searched=searched, url=url):

                def respond(request):
                    payload = json.loads(request.content)
                    self.assertEqual(
                        payload["tools"],
                        [
                            {
                                "type": "web_search",
                                "user_location": {
                                    "type": "approximate",
                                    "country": "BR",
                                },
                            }
                        ],
                    )
                    self.assertEqual(payload["tool_choice"], "required")
                    self.assertEqual(payload["model"], "fixture-search")
                    self.assertFalse(payload["store"])
                    text = "Public fact. [Source]"
                    content = {
                        "type": "output_text",
                        "text": text,
                        "annotations": [
                            {
                                "type": "url_citation",
                                "start_index": 13,
                                "end_index": len(text),
                                "url": url,
                                "title": "Source",
                            }
                        ],
                    }
                    output = [{"type": "message", "content": [content]}]
                    if searched:
                        output.insert(
                            0, {"type": "web_search_call", "status": "completed"}
                        )
                    return httpx.Response(
                        200, json={"status": "completed", "output": output}
                    )

                engine = OpenAIWebSearch(
                    "fixture-search", transport=httpx.MockTransport(respond)
                )
                reserve = Mock(search=AsyncMock(return_value={"engine": "reserve"}))
                result = await DirectResearch([engine, reserve]).search(
                    "public question"
                )
                if searched and url.startswith("https:"):
                    self.assertEqual(
                        result["sources"], [{"title": "Source", "url": url}]
                    )
                    self.assertIn("Public fact.", result["text"])
                    reserve.search.assert_not_awaited()
                else:
                    self.assertEqual(result, {"engine": "reserve"})
                    reserve.search.assert_awaited_once_with("public question")
