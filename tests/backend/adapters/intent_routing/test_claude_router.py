"""Verify the Claude Messages tool protocol for intent classification and selection."""

import json
import unittest
from unittest.mock import patch

import httpx

from xupon.adapters.intent_routing.claude.router import ClaudeIntentRouter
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
