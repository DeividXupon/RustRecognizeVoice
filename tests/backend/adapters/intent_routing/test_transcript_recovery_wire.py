"""Verify contextual transcript repair on the production intent transports."""

import json
import unittest
from unittest.mock import patch

import httpx

from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
from xupon.adapters.intent_routing.groq.router import GroqIntentRouter
from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.adapters.intent_routing.openai.router import OpenAIIntentRouter
from xupon.adapters.intent_routing.openrouter.router import OpenRouterIntentRouter
from xupon.conversation.routing.contracts import SUMMARY_FIELD, RouteStep
from xupon.conversation.routing.recovery import TranscriptRecovery


class FixtureAuth:
    """Supply a synthetic Vertex credential to the mock transport."""

    async def token(self) -> str:
        """Return a fixture bearer token."""
        return "fixture"


class TranscriptRecoveryWireTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the structured repair on every configured intent provider."""

    async def test_recovery_sends_one_request_with_context_and_no_tool_declarations(
        self,
    ):
        """Given every supported intent transport and scoped evidence about Lisbon,
        When the production adapter requests recovery,
        Then one structured request returns a validated correction and decision.

        Source: docs/engineering/intent-routing.md#recover-unclear-transcription
        """
        noisy = "O que visitar em Lis boa?"
        corrected = "O que visitar em Lisboa?"
        context = ({SUMMARY_FIELD: "- Lisboa: Asked what to visit"},)
        encoded = json.dumps(
            {
                "edits": [{"source": "Lis boa", "replacement": "Lisboa"}],
                "decision": {
                    "steps": [{"path": "conversation.answer", "text": corrected}]
                },
            }
        )

        for kind in (
            GeminiIntentRouter,
            KiloIntentRouter,
            GroqIntentRouter,
            OpenAIIntentRouter,
            OpenRouterIntentRouter,
        ):
            with self.subTest(provider=kind.__name__):

                def respond(request: httpx.Request) -> httpx.Response:
                    """Return the same validated decision through each provider's wire shape."""
                    payload = json.loads(request.content)
                    self.assertNotIn("tools", payload)
                    if "generationConfig" in payload:
                        evidence = json.loads(
                            payload["contents"][0]["parts"][0]["text"]
                        )
                        schema = payload["generationConfig"]["responseJsonSchema"]
                        data = {
                            "candidates": [
                                {
                                    "finishReason": "STOP",
                                    "content": {"parts": [{"text": encoded}]},
                                }
                            ]
                        }
                    else:
                        evidence = json.loads(payload["messages"][1]["content"])
                        schema = payload["response_format"]["json_schema"]["schema"]
                        data = {
                            "choices": [
                                {
                                    "finish_reason": "stop",
                                    "message": {"content": encoded},
                                }
                            ]
                        }
                    self.assertEqual(
                        evidence,
                        {"utterance": noisy, "speech_language": "pt-BR", **context[0]},
                    )
                    self.assertEqual(set(schema["properties"]), {"edits", "decision"})
                    calls.append(request)
                    return httpx.Response(200, json=data)

                calls: list[httpx.Request] = []
                transport = httpx.MockTransport(respond)
                if kind is GeminiIntentRouter:
                    router = kind(
                        VertexClient("project", "fixture", FixtureAuth(), transport),
                        "pt-BR",
                    )
                else:
                    router = kind("fixture", "pt-BR", transport)
                with patch.dict(
                    "os.environ",
                    {
                        "KILO_API_KEY": "fixture",
                        "GROQ_API_KEY": "fixture",
                        "OPENROUTER_API_KEY": "fixture",
                        "OPENAI_API_KEY": "fixture",
                    },
                ):
                    try:
                        recovered = await router.recover_transcript(noisy, (), context)
                    finally:
                        await router.aclose()
                self.assertEqual(
                    recovered,
                    TranscriptRecovery(
                        corrected, (RouteStep("conversation.answer", corrected),)
                    ),
                )
                self.assertEqual(len(calls), 1)
