"""Exercise Kimi intent routing and production provider composition with a synthetic gateway."""

import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.bootstrap.providers import ProviderSettings, ReplyOptions
from xupon.bootstrap.regional import message
from xupon.bootstrap.routed_replies import kilo_writer, routed_replies
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import (
    SUMMARY_FIELD,
    Clarification,
    RouteStep,
    RouterUnavailable,
    RoutingError,
    TopicNote,
)

KIMI = "moonshotai/kimi-k2.6"


def completion(finish: str, **fields: object) -> httpx.Response:
    """Return one complete gateway candidate with synthetic message fields."""
    return httpx.Response(
        200, json={"choices": [{"finish_reason": finish, "message": fields}]}
    )


def function(name: str, arguments: str) -> dict[str, object]:
    """Return one synthetic native tool call."""
    return {
        "id": "call-fixture",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


class KiloIntentTests(unittest.IsolatedAsyncioTestCase):
    async def test_kilo_rate_limit_reports_ip_quota_only_when_identified(self) -> None:
        """Given either the documented IP quota rejection or another provider 429,
        When the Kilo intent router requests a classification,
        Then the error names the 200-request quota only when Kilo identifies it.

        Source: docs/guides/providers.md#connect-kilo-gateway
        """
        for detail, key in (
            (
                "Rate limit exceeded for free models. Please try again later.",
                "kilo.quota",
            ),
            ("Provider returned error", "kilo.rate_limited"),
        ):
            with (
                self.subTest(key=key),
                patch(
                    "xupon.adapters.intent_routing.kilo.router.api_key", return_value=""
                ),
            ):
                router = KiloIntentRouter(
                    KIMI,
                    "en",
                    httpx.MockTransport(
                        lambda _: httpx.Response(
                            429, json={"error": {"message": detail, "code": 429}}
                        )
                    ),
                )
                self.addAsyncCleanup(router.aclose)
                with self.assertRaises(RouterUnavailable) as error:
                    await router.classify("Hello", ("conversation.answer",))
                self.assertEqual(str(error.exception), message(key, spoken=True))

    async def test_kimi_preserves_local_session_context_and_topic_updates(self) -> None:
        """Given four eligible recent records and a summary attached to a Kimi retry,
        When the router receives the follow-up classification,
        Then the summary stays separate and diagnostics keep the returned route path.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        text = "E o Quarteto Fantástico?"
        records = [
            {"path": "conversation.answer", "entities": [name]}
            for name in ("LEGO", "Marvel", "Stan Lee", "LEGO Marvel")
        ]
        summary = "- LEGO Marvel: Asked about playable characters"
        topic = TopicNote("LEGO Marvel", "Asked about the Fantastic Four")

        def respond(request: httpx.Request) -> httpx.Response:
            """Require the current utterance and bounded continuation evidence."""
            body = json.loads(request.content)
            evidence = json.loads(body["messages"][1]["content"])
            self.assertEqual(evidence["utterance"], text)
            self.assertEqual(evidence["recent_records"], records)
            self.assertEqual(evidence[SUMMARY_FIELD], summary)
            return completion(
                "stop",
                content=json.dumps(
                    {
                        "steps": [
                            {
                                "path": "conversation.answer",
                                "text": text,
                                "topic": {
                                    "subject": topic.subject,
                                    "detail": topic.detail,
                                },
                            }
                        ]
                    }
                ),
            )

        router = KiloIntentRouter(KIMI, "pt-BR", httpx.MockTransport(respond))
        self.addAsyncCleanup(router.aclose)
        with (
            patch.dict("os.environ", {"KILO_API_KEY": "fixture"}, clear=True),
            patch("xupon.storage.telemetry.active", return_value=object()),
            patch("xupon.storage.telemetry.record_provider") as recorded,
        ):
            steps = await router.classify(
                text, [], [*records, {SUMMARY_FIELD: summary}]
            )
        self.assertEqual(steps, (RouteStep("conversation.answer", text, topic=topic),))
        self.assertEqual(
            recorded.call_args.kwargs["diagnostics"],
            {
                "operation": "classify",
                "response": {
                    "http_status": 200,
                    "body": {
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {
                                    "content": {
                                        "steps": [{"path": "conversation.answer"}]
                                    }
                                },
                            }
                        ]
                    },
                },
            },
        )

    async def test_kilo_routes_and_writes_without_a_google_project_or_token(
        self,
    ) -> None:
        """Given the Kilo router and writer with independent model IDs,
        When a Portuguese weather turn goes through production composition,
        Then the default ERNIE router requires a validated weather function and Kimi writes the result without Google auth.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        text = "Qual é o clima em Lisboa?"
        bodies = []

        def respond(request: httpx.Request) -> httpx.Response:
            """Exercise each wire boundary while retaining only synthetic payloads."""
            self.assertEqual(request.url.host, "ai-gateway.kilo.ai")
            self.assertEqual(
                request.headers["authorization"], "Bearer fixture-kilo-key"
            )
            body = json.loads(request.content)
            bodies.append(body)
            if body.get("stream"):
                events = [
                    {
                        "choices": [
                            {
                                "delta": {"content": "Lisboa está amena."},
                                "finish_reason": None,
                            }
                        ]
                    },
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ]
                return httpx.Response(
                    200,
                    text="".join(
                        "data: " + json.dumps(event) + "\n\n" for event in events
                    )
                    + "data: [DONE]\n\n",
                )
            if "tools" in body:
                return completion(
                    "tool_calls",
                    tool_calls=[
                        function(
                            "consultar_clima", '{"local":"Lisboa","dias_a_frente":0}'
                        )
                    ],
                )
            return completion(
                "stop",
                content=json.dumps(
                    {"steps": [{"path": "tools.weather", "text": text}]}
                ),
            )

        transport = httpx.MockTransport(respond)
        router_http = httpx.AsyncClient(transport=transport)
        writer_http = httpx.AsyncClient(transport=transport)
        forecast = AsyncMock(return_value={"temperature": 18})
        with (
            patch.dict("os.environ", {"KILO_API_KEY": "fixture-kilo-key"}, clear=True),
            patch("httpx.AsyncClient", side_effect=[router_http, writer_http]),
            patch(
                "xupon.adapters.auth.google.project.resolve_project",
                side_effect=AssertionError("Google project resolution"),
            ),
            patch(
                "xupon.adapters.auth.google.credentials.get_google_auth",
                side_effect=AssertionError("Google authentication"),
            ),
        ):
            settings = ProviderSettings(
                router="kilo", llm="kilo", kilo_model="moonshotai/kimi-k2.5"
            )
            options = ReplyOptions(
                None,
                False,
                None,
                SimpleNamespace(forecast=forecast),
                None,
                None,
                settings,
            )
            answers = routed_replies(options, kilo_writer)
            try:
                reply = [
                    part
                    async for part in answers.stream(
                        text, [{"role": "model", "text": "writer-only fixture"}]
                    )
                ]
            finally:
                await answers.aclose()
        self.assertIn("Lisboa está amena.", reply)
        forecast.assert_awaited_once()
        classification, selection, writing = bodies
        self.assertEqual(
            [body["model"] for body in bodies],
            [
                "baidu/ernie-5.5-flash-preview:free",
                "baidu/ernie-5.5-flash-preview:free",
                "moonshotai/kimi-k2.5",
            ],
        )
        self.assertEqual(classification["response_format"]["type"], "json_schema")
        self.assertEqual(
            json.loads(classification["messages"][1]["content"])["utterance"], text
        )
        self.assertNotIn("tools", classification)
        self.assertEqual(
            [item["function"]["name"] for item in selection["tools"]],
            ["consultar_clima", "clarify_consultar_clima"],
        )
        self.assertEqual(selection["tool_choice"], "required")
        self.assertFalse(selection["parallel_tool_calls"])
        self.assertNotIn("tools", writing)
        self.assertNotIn("writer-only fixture", json.dumps([classification, selection]))
        self.assertIn("writer-only fixture", json.dumps(writing))
        self.assertIn("18", json.dumps(writing))
        self.assertTrue(router_http.is_closed)
        self.assertTrue(writer_http.is_closed)

    async def test_kimi_validates_clarifications_and_rejects_undeclared_or_malformed_calls(
        self,
    ) -> None:
        """Given a Kimi weather selection and branch-local tool definitions,
        When the gateway returns a clarification, an unsupported function, or invalid arguments,
        Then only the valid clarification is accepted.

        Source: docs/engineering/intent-routing.md#add-a-capability
        """
        outcomes = iter(
            [
                [function("clarify_consultar_clima", '{"question":"Qual cidade?"}')],
                [function("calendario", "{}")],
                [function("consultar_clima", '["Lisboa"]')],
                [function("consultar_clima", "{}"), function("consultar_clima", "{}")],
            ]
        )
        router = KiloIntentRouter(
            KIMI,
            "pt-BR",
            httpx.MockTransport(
                lambda _: completion("tool_calls", tool_calls=next(outcomes))
            ),
        )
        self.addAsyncCleanup(router.aclose)
        step = RouteStep("tools.weather", "E o clima?")
        tools = tools_for(step.path)
        with patch.dict("os.environ", {"KILO_API_KEY": "fixture"}, clear=True):
            self.assertEqual(
                await router.select(step, tools),
                Clarification("Qual cidade?", "consultar_clima"),
            )
            for outcome in ("undeclared", "invalid arguments", "multiple calls"):
                with self.subTest(outcome=outcome), self.assertRaises(RoutingError):
                    await router.select(step, tools)

    async def test_incomplete_candidate_keeps_local_validation_details(self) -> None:
        """Given an HTTP 200 response containing a truncated Kilo completion,
        When intent classification rejects the candidate,
        Then diagnostics preserve the local error and both finish reasons.

        Source: docs/engineering/storage.md#conversation-and-diagnostics
        """
        router = KiloIntentRouter(
            KIMI,
            "pt-BR",
            httpx.MockTransport(
                lambda _: completion("length", content="fixture private output")
            ),
        )
        self.addAsyncCleanup(router.aclose)
        with (
            patch.dict("os.environ", {"KILO_API_KEY": "fixture"}, clear=True),
            patch("xupon.storage.telemetry.active", return_value=object()),
            patch("xupon.storage.telemetry.record_provider") as recorded,
            self.assertRaises(RoutingError),
        ):
            await router.classify("Hello", [])
        self.assertEqual(
            recorded.call_args.kwargs["diagnostics"],
            {
                "operation": "classify",
                "local_error": "Incomplete Kilo routing candidate",
                "response": {
                    "http_status": 200,
                    "validation": {
                        "expected_candidate_count": 1,
                        "candidate_count": 1,
                        "expected_finish_reason": "stop",
                        "finish_reason": "length",
                    },
                },
            },
        )

    async def test_kimi_auth_error_hides_gateway_response(self) -> None:
        """Given a configured Kilo intent provider,
        When the gateway rejects its credential,
        Then the router raises a localized diagnostic with no remote response text.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        router = KiloIntentRouter(
            KIMI,
            "en-US",
            httpx.MockTransport(lambda _: httpx.Response(401, text="private-fixture")),
        )
        self.addAsyncCleanup(router.aclose)
        with (
            patch.dict("os.environ", {"KILO_API_KEY": "fixture"}, clear=True),
            self.assertRaises(RouterUnavailable) as failure,
        ):
            await router.classify("Hello", [])
        self.assertIn("Kilo", str(failure.exception))
        self.assertNotIn("private-fixture", str(failure.exception))
