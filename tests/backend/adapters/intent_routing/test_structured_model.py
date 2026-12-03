"""Exercise structured request semantics through each configured intent transport."""

import asyncio
import json
import unittest
from unittest.mock import Mock, patch

import httpx
from jsonschema import Draft202012Validator

from tests.support.request_steps import policy, resolved
from xupon.adapters.intent_routing.claude.router import ClaudeIntentRouter
from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
from xupon.adapters.intent_routing.groq.router import GroqIntentRouter
from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.adapters.intent_routing.openai.router import OpenAIIntentRouter
from xupon.adapters.intent_routing.openrouter.router import OpenRouterIntentRouter
from xupon.conversation.requests.contracts import (
    Input,
    RequestContext,
    StructuredIntent,
)
from xupon.conversation.requests.schemas import policy_schema
from xupon.conversation.requests.semantics import Semantics
from xupon.conversation.routing.cascade import RouterCascade
from xupon.conversation.routing.catalogue import tools_for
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

    async def test_context_topic_does_not_invalidate_grounded_references(self):
        """Given a valid rewrite with an optional, bounded conversation topic,
        When a hosted resolver returns topics of 79, 80 or 81 characters or omits it,
        Then the rewrite and its reference survive and only eligible short topics are kept.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        original = "Check the weather there tomorrow."
        rewrite = "Check the weather in Lisbon tomorrow."
        subject = "A" * 81
        samples = iter((subject[:79], subject[:80], subject, None))
        reference = {
            "reference": "there",
            "value": "Lisbon",
            "source": "conversation_history",
            "source_id": "fixture",
        }
        history = [{"id": "fixture", "question": f"Lisbon {subject}", "answer": ""}]

        def respond(_request):
            """Return the same grounded rewrite with a different optional topic."""
            topic = next(samples)
            result = resolved(rewrite, ids=["fixture"], refs=[reference], topic=topic)
            if topic is None:
                del result["relevant_context"]["current_topic"]
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(result)},
                        }
                    ]
                },
            )

        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture"))
        router = OpenAIIntentRouter("fixture", "en", httpx.MockTransport(respond))
        self.addAsyncCleanup(router.aclose)
        for expected in (subject[:79], subject[:80], "", ""):
            with self.subTest(expected_length=len(expected)):
                result = await Semantics(router).resolve(
                    Input(original, original, "text"), history, "", None
                )
                self.assertEqual(result.current_topic, expected)
                self.assertEqual(result.resolved_message, rewrite)
                self.assertEqual(result.history_ids, ("fixture",))
                self.assertEqual(
                    [ref.value for ref in result.resolved_references], ["Lisbon"]
                )

    async def test_vertex_policy_keeps_calendar_batch_limits_in_local_validation(self):
        """Given weather and a calendar operation supporting batches of 50 events,
        When Vertex receives the compact policy response schema,
        Then a 50-event plan is accepted locally and a 51-event plan is rejected.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        tools = (*tools_for("tools.calendar"), *tools_for("tools.weather"))
        schema = policy_schema(tools)
        sizes = iter((50, 51))

        def respond(request):
            """Check that tool argument rules stay in the request evidence and local schema."""
            body = json.loads(request.content)
            fields = body["generationConfig"]["responseJsonSchema"]["properties"]
            remaining = fields["remaining_actions"]
            self.assertEqual(remaining["maxItems"], 15)
            self.assertEqual(
                fields["action"], remaining["items"]["properties"]["action"]
            )
            (tool,) = [
                branch["properties"]
                for branch in fields["action"]["anyOf"]
                if "tool" in branch["properties"]
            ]
            self.assertEqual(tool["tool"]["enum"], ["calendario", "consultar_clima"])
            self.assertEqual(tool["arguments"]["type"], "string")
            count = next(sizes)
            result = policy(
                "execute_tool",
                {
                    "tool": "calendario",
                    "arguments": json.dumps(
                        {
                            "acao": "criar_lote",
                            "eventos": [
                                {"data": "2035-01-08", "titulo": f"Fixture {i}"}
                                for i in range(count)
                            ],
                        }
                    ),
                    "source_quote": "Schedule these visits.",
                },
            )
            self.assertIn('"maxItems": 50', body["contents"][0]["parts"][0]["text"])
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": json.dumps(result)}]},
                        }
                    ]
                },
            )

        router = GeminiIntentRouter(
            VertexClient(
                "fixture", "fixture-model", FixtureAuth(), httpx.MockTransport(respond)
            ),
            "en",
        )
        self.addAsyncCleanup(router.aclose)
        evidence = {"tools": [tool.as_mcp() for tool in tools]}
        valid = await router.complete_structured(
            "decide_policy", INSTRUCTION, evidence, schema
        )
        self.assertEqual(valid["decision"], "execute_tool")
        self.assertEqual(len(valid["action"]["arguments"]["eventos"]), 50)
        with self.assertRaises(RoutingError):
            await router.complete_structured(
                "decide_policy", INSTRUCTION, evidence, schema
            )

    async def test_policy_schema_requires_action_fields_on_the_wire(self):
        """Given a forecast tool and a policy with a direct reply after the lookup,
        When the policy stage sends its response schema through Kilo,
        Then it accepts the typed plan and rejects empty reply actions and tool arguments.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        text = "What is the weather in Lisbon?"
        action = {
            "tool": "consultar_clima",
            "arguments": {"local": "Lisbon", "dias_a_frente": 0},
            "source_quote": text,
        }
        reply = {"decision": "respond", "action": {"focus": "Report the forecast."}}
        plan = policy("execute_tool", action, remaining=[reply])

        def respond(request):
            """Check the policy stage schema actually transmitted to the gateway."""
            body = json.loads(request.content)
            schema = body["response_format"]["json_schema"]["schema"]
            validator = Draft202012Validator(schema)
            self.assertTrue(validator.is_valid(plan))
            self.assertTrue(validator.is_valid(policy("respond", reply["action"])))
            for invalid in (
                policy("respond", {}),
                policy("execute_tool", {**action, "arguments": {}}),
                {**plan, "remaining_actions": [{**reply, "action": {}}]},
            ):
                self.assertFalse(validator.is_valid(invalid), invalid)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": json.dumps(plan)},
                        }
                    ]
                },
            )

        router = KiloIntentRouter("fixture-model", "en", httpx.MockTransport(respond))
        self.addAsyncCleanup(router.aclose)
        semantics = Semantics(router)
        item = Input(text, text)
        request = RequestContext("forecast", [item], max_replans=0)
        request.resolutions.append(await semantics.resolve(item, (), "", None))
        request.intents.append(
            StructuredIntent(text, text, "information_retrieval", (), {}, (), (), ())
        )
        with patch(
            "xupon.adapters.intent_routing.kilo.router.api_key", return_value=""
        ):
            result = await semantics.decide(request, tools_for("tools.weather"), {})
        self.assertEqual(
            [step.decision for step in result.steps], ["execute_tool", "respond"]
        )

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
