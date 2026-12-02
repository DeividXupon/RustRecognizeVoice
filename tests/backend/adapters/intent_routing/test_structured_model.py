"""Exercise structured request semantics through each configured intent transport."""

import asyncio
import json
import unittest
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.intent_routing.claude.router import ClaudeIntentRouter
from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
from xupon.adapters.intent_routing.groq.router import GroqIntentRouter
from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.adapters.intent_routing.openai.router import OpenAIIntentRouter
from xupon.adapters.intent_routing.openrouter.router import OpenRouterIntentRouter
from xupon.conversation.routing.cascade import RouterCascade
from xupon.conversation.routing.contracts import RoutingError

OPERATION = "understand_intent"
INSTRUCTION = "Return the goal of this request."
EVIDENCE = {"original_message": "Find the cathedral."}
SCHEMA = {
    "type": "object",
    "properties": {"goal": {"type": "string"}},
    "required": ["goal"],
    "additionalProperties": False,
}
COUNTS = {"promptTokenCount": 20, "candidatesTokenCount": 10}


class FixtureAuth:
    """Supply a synthetic Vertex bearer token."""

    async def token(self) -> str:
        """Return the fixture credential without external authentication."""
        return "fixture-api-key"


class StructuredModelTests(unittest.IsolatedAsyncioTestCase):
    """Evaluate transport encoding, local schema enforcement and cancellation."""

    def mock_response(self, payload, valid):
        """Assert that the operation sends only its assigned payload and result schema."""
        result = {"goal": "Locate the cathedral."} if valid else {"secret": "reject-me"}
        if "generationConfig" in payload:
            self.assertEqual(
                payload["systemInstruction"]["parts"][0]["text"], INSTRUCTION
            )
            self.assertEqual(payload["generationConfig"]["responseJsonSchema"], SCHEMA)
            self.assertNotIn("tools", payload)
            self.assertEqual(
                json.loads(payload["contents"][0]["parts"][0]["text"]), EVIDENCE
            )
            return {
                "usageMetadata": COUNTS,
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(result)}]},
                    }
                ],
            }
        self.assertEqual(json.loads(payload["messages"][-1]["content"]), EVIDENCE)
        if "system" in payload:
            self.assertTrue(payload["system"].startswith(INSTRUCTION))
            self.assertEqual(len(payload["tools"]), 1)
            self.assertEqual(payload["tools"][0]["name"], OPERATION)
            self.assertEqual(payload["tools"][0]["input_schema"], SCHEMA)
            return {
                "usage": {"input_tokens": 20, "output_tokens": 10},
                "stop_reason": "tool_use",
                "content": [
                    {
                        "type": "tool_use",
                        "name": OPERATION,
                        "id": "result",
                        "input": result,
                    }
                ],
            }
        self.assertEqual(payload["messages"][0]["content"], INSTRUCTION)
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["response_format"]["json_schema"]["name"], OPERATION)
        self.assertEqual(payload["response_format"]["json_schema"]["schema"], SCHEMA)
        return {
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(result)}}
            ],
        }

    async def test_structured_operations_are_scoped_validated_and_measured(self):
        """Given a dedicated intent model and valid plus invalid provider responses,
        When it is called for one semantic stage, then evidence and the schema are
        passed through, malformed output is rejected, and only safe metrics are recorded.

        Source: docs/engineering/providers.md#provider-failure-diagnostics
        """
        for adapter in (
            ClaudeIntentRouter,
            GeminiIntentRouter,
            GroqIntentRouter,
            KiloIntentRouter,
            OpenAIIntentRouter,
            OpenRouterIntentRouter,
        ):
            results = iter((True, False))

            def respond(request):
                """Return schema-valid and malformed results through the provider's format."""
                body = self.mock_response(json.loads(request.content), next(results))
                return httpx.Response(200, json=body)

            transport = httpx.MockTransport(respond)
            router = (
                GeminiIntentRouter(
                    VertexClient("fixture", "fixture-model", FixtureAuth(), transport),
                    "en",
                )
                if adapter is GeminiIntentRouter
                else adapter("fixture-model", "en", transport)
            )
            with (
                self.subTest(adapter=adapter.__name__),
                patch.dict(
                    "os.environ",
                    {
                        key + "_API_KEY": "fixture-api-key"
                        for key in (
                            "ANTHROPIC",
                            "GROQ",
                            "KILO",
                            "OPENAI",
                            "OPENROUTER",
                        )
                    },
                ),
                patch("xupon.storage.telemetry.active", return_value=Mock()),
                patch("xupon.storage.telemetry.record_provider") as record,
            ):
                try:
                    self.assertEqual(
                        await router.complete_structured(
                            OPERATION, INSTRUCTION, EVIDENCE, SCHEMA
                        ),
                        {"goal": "Locate the cathedral."},
                    )
                    with self.assertRaises(RoutingError):
                        await router.complete_structured(
                            OPERATION, INSTRUCTION, EVIDENCE, SCHEMA
                        )
                finally:
                    await router.aclose()
                self.assertEqual(record.call_count, 2)
                for call, outcome in zip(
                    record.call_args_list, ("done", "error"), strict=True
                ):
                    self.assertEqual(call.args[5], outcome)
                    self.assertEqual(call.args[7], COUNTS)
                    self.assertEqual(call.kwargs["diagnostics"]["operation"], OPERATION)
                    self.assertNotIn("cathedral", str(call))
                    self.assertNotIn("reject-me", str(call))
                    self.assertNotIn("fixture-api-key", str(call))

    async def test_structured_cascade_stops_on_success_or_cancelled_attempt(self):
        """Given an ordered model backup and a stage failure or cancellation,
        When the cascade attempts the stage, then it uses the reserve for a failure
        and stops immediately for cancellation.

        Source: docs/engineering/providers.md#provider-cascades
        """
        for problem in (RoutingError("Invalid structure"), asyncio.CancelledError()):
            calls = []

            class Fixture:
                """Record each stage operation before returning a result or failing."""

                def __init__(self, name):
                    self.name = name

                async def complete_structured(self, operation, system, payload, schema):
                    """Reuse the caller's stage and payload across fallback attempts."""
                    calls.append((self.name, operation, system, payload, schema))
                    if self.name == "primary":
                        raise problem
                    return {"goal": "Locate the cathedral."}

                async def aclose(self):
                    """The fixture has no network resources."""

            router = RouterCascade(
                {
                    "primary": lambda: Fixture("primary"),
                    "reserve": lambda: Fixture("reserve"),
                },
                "routing",
            )
            try:
                operation_args = (OPERATION, INSTRUCTION, EVIDENCE, SCHEMA)
                if isinstance(problem, asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):
                        await router.complete_structured(*operation_args)
                    self.assertEqual(calls, [("primary", *operation_args)])
                else:
                    self.assertEqual(
                        await router.complete_structured(*operation_args),
                        {"goal": "Locate the cathedral."},
                    )
                    self.assertEqual(
                        calls,
                        [("primary", *operation_args), ("reserve", *operation_args)],
                    )
            finally:
                await router.aclose()
