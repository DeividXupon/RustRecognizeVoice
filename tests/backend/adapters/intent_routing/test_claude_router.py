"""Verify the Claude Messages tool protocol for intent classification and selection."""

import json
import unittest
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator

from tests.support.request_steps import policy
from xupon.adapters.intent_routing.claude.router import ClaudeIntentRouter
from xupon.conversation.requests.schemas import parse_policy, policy_schema
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import (
    Clarification,
    RouteStep,
    RoutingError,
    ToolSpec,
)
from xupon.storage.provider_details import failure_response


def tool(name, arguments):
    """Build one native Claude tool-use block."""
    return {"type": "tool_use", "id": "toolu_fixture", "name": name, "input": arguments}


class ClaudeRouterTests(unittest.IsolatedAsyncioTestCase):
    async def test_claude_policy_uses_json_and_validates_decoded_tool_parameters(self):
        """Given a plan with calendar and weather calls and a reply,
        When Claude proposes it using constrained JSON output,
        Then valid decoded actions pass and incompatible calendar parameters are rejected.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"))
        tools = (*tools_for("tools.calendar"), *tools_for("tools.weather"))
        schema = policy_schema(tools)
        starting_args = {"acao": "consultar", "data": "2035-01-08", "escopo": "dia"}
        inputs = iter((starting_args, {**starting_args, "titulo": "Invalid on a read"}))
        plan = policy(
            "execute_tool",
            {
                "tool": "calendario",
                "arguments": "",
                "source_quote": "Check the calendar for 2035-01-08.",
            },
            remaining=[
                {
                    "decision": "execute_tool",
                    "action": {
                        "tool": "consultar_clima",
                        "arguments": '{"local":"Lisbon","dias_a_frente":1}',
                        "source_quote": "Give the forecast for Lisbon tomorrow.",
                    },
                },
                {"decision": "respond", "action": {"focus": "Summarize both results."}},
            ],
        )

        def respond(request):
            """Validate the projected schema separately from the production argument checks."""
            body = json.loads(request.content)
            output = body["output_config"]["format"]
            self.assertEqual(output["type"], "json_schema")
            self.assertNotIn("tools", body)
            evidence = json.loads(body["messages"][0]["content"])
            self.assertEqual(evidence["tools"], [tool.as_mcp() for tool in tools])
            plan["action"]["arguments"] = json.dumps(next(inputs))
            self.assertTrue(Draft202012Validator(output["schema"]).is_valid(plan))
            return httpx.Response(
                200,
                json={
                    "stop_reason": "end_turn",
                    "content": [
                        {"type": "thinking", "thinking": "Synthetic metadata."},
                        {"type": "text", "text": json.dumps(plan)},
                    ],
                },
            )

        router = ClaudeIntentRouter("fixture", "en", httpx.MockTransport(respond))
        self.addAsyncCleanup(router.aclose)
        evidence = {"tools": [tool.as_mcp() for tool in tools]}
        result = parse_policy(
            await router.complete_structured(
                "decide_policy", "Plan the request.", evidence, schema
            ),
            schema,
        )
        self.assertEqual(
            [step.decision for step in result.steps],
            ["execute_tool", "execute_tool", "respond"],
        )
        self.assertEqual(result.steps[0].action["arguments"], starting_args)
        self.assertEqual(
            result.steps[1].action["arguments"], {"local": "Lisbon", "dias_a_frente": 1}
        )
        with self.assertRaises(RoutingError) as caught:
            await router.complete_structured(
                "decide_policy", "Plan the request.", evidence, schema
            )
        diagnostic = failure_response(caught.exception)
        self.assertEqual(diagnostic["reason"], "invalid_decision")
        self.assertEqual(diagnostic["http_status"], 200)

    async def test_claude_routes_repairs_and_selects_branch_tools(self):
        """Given only the allowed weather branch and scoped routing history,
        When Claude classifies, selects a clarification and repairs a transcript,
        Then each request offers only its operation's tools and validates the decision.

        Source: docs/guides/providers.md#claude
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"))
        text = "Weather in Lisbon?"
        step = RouteStep("tools.weather", text)
        requests = []
        blocks = iter(
            (
                tool("route_decision", {"steps": [{"path": step.path, "text": text}]}),
                tool("clarify_forecast", {"question": "Which day?"}),
                tool(
                    "transcript_recovery",
                    {
                        "edits": [{"source": "Lisbom", "replacement": "Lisbon"}],
                        "decision": {"steps": [{"path": step.path, "text": text}]},
                    },
                ),
            )
        )

        def respond(request):
            self.assertEqual(request.url.path, "/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "fixture")
            body = json.loads(request.content)
            self.assertEqual(body["model"], "fixture-intent")
            self.assertEqual(len(body["messages"]), 1)
            requests.append([spec["name"] for spec in body["tools"]])
            return httpx.Response(
                200, json={"stop_reason": "tool_use", "content": [next(blocks)]}
            )

        router = ClaudeIntentRouter(
            "fixture-intent", "English", httpx.MockTransport(respond)
        )
        self.addAsyncCleanup(router.aclose)
        self.assertEqual(await router.classify(text, [step.path]), (step,))
        spec = ToolSpec(
            "forecast", "Get a forecast.", {"type": "object", "properties": {}}
        )
        self.assertEqual(
            await router.select(step, [spec]), Clarification("Which day?", "forecast")
        )
        repair = await router.recover_transcript("Weather in Lisbom?", [step.path])
        self.assertEqual(repair.steps, (step,))
        self.assertEqual(
            requests,
            [
                ["route_decision"],
                ["forecast", "clarify_forecast"],
                ["transcript_recovery"],
            ],
        )

    async def test_claude_rejects_unavailable_or_incomplete_decisions(self):
        """Given native tool calls with unoffered names, invalid paths or partial decisions,
        When the Claude router validates them,
        Then it raises a routing error retaining the redacted provider response.

        Source: docs/guides/providers.md#claude
        """
        self.enterContext(patch.dict("os.environ", ANTHROPIC_API_KEY="fixture-secret"))
        decision = tool(
            "route_decision", {"steps": [{"path": "unlisted", "text": "test"}]}
        )
        for reason, blocks in (
            ("tool_use", [decision]),
            ("max_tokens", [decision]),
            ("tool_use", [decision, decision]),
            ("tool_use", [tool("offered_elsewhere", {})]),
        ):
            with self.subTest(reason=reason, blocks=blocks):
                response = {
                    "stop_reason": reason,
                    "content": blocks,
                    "extra": "fixture-secret",
                }
                router = ClaudeIntentRouter(
                    "fixture",
                    "English",
                    httpx.MockTransport(lambda _: httpx.Response(200, json=response)),
                )
                self.addAsyncCleanup(router.aclose)
                with self.assertRaises(RoutingError) as caught:
                    await router.classify("test", ["tools.weather"])
                diagnostic = failure_response(caught.exception)
                self.assertEqual(diagnostic["body"]["extra"], "[REDACTED]")
