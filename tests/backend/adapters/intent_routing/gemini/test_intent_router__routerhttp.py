"""The LLM adapter exchanges read-only routing decisions using isolated Vertex HTTP requests."""

import asyncio
import json
import unittest
from unittest.mock import patch
import httpx
from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import (
    SUMMARY_FIELD,
    Clarification,
    RouteStep,
    RouterUnavailable,
    RoutingError,
    TopicNote,
)
from xupon.adapters.auth.google.credentials import CloudAuthError
from xupon.bootstrap.regional import message
from xupon.conversation.tools import ToolCall
from tests.support.intent_router import Token, candidate, decision, function


class RouterHTTPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.responses = []
        self.requests = []

        async def respond(request):
            self.assertEqual(request.url.host, "aiplatform.googleapis.com")
            self.assertIn("gemini-3.5-flash-lite:generateContent", request.url.path)
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json=self.responses.pop(0))

        self.router = GeminiIntentRouter(
            VertexClient(
                "test-project",
                "gemini-3.5-flash-lite",
                Token(),
                httpx.MockTransport(respond),
            ),
            "pt-BR",
        )

    async def asyncTearDown(self):
        await self.router.aclose()

    async def test_connection_pool_is_reused_and_closed_with_the_router(self) -> None:
        """Given the isolated intent model and a controlled transport,
        When several requests are followed by shutdown,
        Then the connection pool is reused and then closed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L59-L69
        """
        real_factory = httpx.AsyncClient
        self.responses.extend(
            [decision({"path": "conversation.answer", "text": "Hi"})] * 2
        )
        with patch(
            "xupon.adapters.intent_routing.gemini.client.httpx.AsyncClient",
            wraps=real_factory,
        ) as factory:
            for _ in range(2):
                await self.router.classify("Hi", [])
            factory.assert_called_once()
            await self.router.aclose()
            with self.assertRaises(RoutingError):
                await self.router.classify("Hi", [])
            factory.assert_called_once()

    async def test_complete_route_has_a_single_call_no_conversation_and_no_tools(
        self,
    ) -> None:
        """Given the isolated intent model and a controlled transport,
        When a self-contained request is classified,
        Then one classification is sent without chat history or tool declarations.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L71-L82
        """
        text = "Veja o clima e leia minha agenda"
        self.responses.append(
            decision(
                {"path": "tools.weather", "text": "Veja o clima"},
                {"path": "tools.calendar", "text": "leia minha agenda"},
            )
        )
        steps = await self.router.classify(text, ("tools.weather", "tools.calendar"))
        self.assertEqual(
            steps,
            (
                RouteStep("tools.weather", "Veja o clima"),
                RouteStep("tools.calendar", "leia minha agenda"),
            ),
        )
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        self.assertNotIn("tools", request)
        values = json.loads(request["contents"][0]["parts"][0]["text"])
        self.assertEqual(values, {"utterance": text, "speech_language": "pt-BR"})
        self.assertNotIn("research.web", json.dumps(request["generationConfig"]))

    async def test_context_pass_sends_up_to_four_records_and_an_optional_summary(
        self,
    ) -> None:
        """Given the isolated intent model and a controlled transport,
        When classification uses recent records and then retries with the session summary,
        Then both calls contain four records and only the retry carries the summary.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        text = "E a de amanhã?"
        self.responses.extend(
            [
                decision(
                    {"path": "needs_context", "text": text, "topic": "unexpected text"}
                ),
                decision(
                    {
                        "path": "tools.weather",
                        "text": text,
                        "topic": {
                            "subject": "Paris",
                            "detail": "Forecast for tomorrow",
                        },
                    }
                ),
            ]
        )
        records = [
            {"path": "old"},
            {"path": "conversation.answer"},
            {"path": "tools.weather", "entities": {"local": "Lyon"}},
            {"path": "tools.weather", "entities": {"local": "Paris"}},
            {"path": "tools.weather", "outcome": "completed"},
        ]
        self.assertEqual(
            (await self.router.classify(text, ["tools.weather"], records))[0].path,
            "needs_context",
        )
        summary = "- Paris: Asked about the weather today"
        self.assertEqual(
            (
                await self.router.classify(
                    text, ["tools.weather"], [*records, {SUMMARY_FIELD: summary}]
                )
            )[0],
            RouteStep(
                "tools.weather", text, topic=TopicNote("Paris", "Forecast for tomorrow")
            ),
        )
        first, retry = [
            json.loads(request["contents"][0]["parts"][0]["text"])
            for request in self.requests
        ]
        self.assertEqual(first["recent_records"], records[-4:])
        self.assertNotIn(SUMMARY_FIELD, first)
        self.assertEqual(retry["recent_records"], records[-4:])
        self.assertEqual(retry[SUMMARY_FIELD], summary)

    async def test_pending_resume_requires_matching_structured_evidence(self) -> None:
        """Given the isolated intent model and a controlled transport,
        When a route claims to resume a pending step,
        Then matching structured evidence is required.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L95-L104
        """
        text = "Amanhã"
        continuation = decision(
            {"path": "tools.calendar", "text": text, "resumes_pending": True}
        )
        self.responses.extend([continuation, continuation, continuation])
        with self.assertRaises(RoutingError):
            await self.router.classify(text, ["tools.calendar"])
        with self.assertRaises(RoutingError):
            await self.router.classify(
                text,
                ["tools.calendar"],
                [{"path": "tools.weather", "outcome": "pending"}],
            )
        steps = await self.router.classify(
            text, ["tools.calendar"], [{"path": "tools.calendar", "outcome": "pending"}]
        )
        self.assertTrue(steps[0].resumes_pending)

    async def test_argument_binding_discloses_only_this_branch_and_accepts_one_native_call(
        self,
    ) -> None:
        """Given the isolated intent model and a controlled transport,
        When a route selects arguments,
        Then only that branch's functions are exposed and one native call is accepted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L106-L118
        """
        step = RouteStep("research.web", "Search the web for public transit updates")
        args = {"consulta": "public transit updates"}
        self.responses.append(function("consultar_web", args))
        self.assertEqual(
            await self.router.select(step, tools_for(step.path)),
            ToolCall("consultar_web", args, "call-1"),
        )
        payload = self.requests[0]
        names = payload["toolConfig"]["functionCallingConfig"]["allowedFunctionNames"]
        self.assertEqual(names, ["consultar_web", "clarify_consultar_web"])
        functions = payload["tools"][0]["functionDeclarations"]
        self.assertEqual([item["name"] for item in functions], names)
        self.assertFalse(functions[0]["parametersJsonSchema"]["additionalProperties"])
        self.assertNotIn("tools.calendar", json.dumps(payload))
        self.assertNotIn("recent_records", payload["contents"][0]["parts"][0]["text"])

    async def test_missing_slot_preserves_validated_known_arguments(self) -> None:
        """Given the isolated intent model and a controlled transport,
        When a tool still lacks a required argument,
        Then validated known values survive the clarification.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L120-L126
        """
        step = RouteStep("tools.calendar", "Remove my calendar event tomorrow")
        self.responses.extend(
            [
                function(
                    "clarify_calendario",
                    {
                        "question": "Which event?",
                        "known_arguments": {"acao": "remover"},
                    },
                ),
                function(
                    "clarify_calendario",
                    {
                        "question": "Which event?",
                        "known_arguments": {"hidden": "secret"},
                    },
                ),
            ]
        )
        self.assertEqual(
            await self.router.select(step, tools_for(step.path)),
            Clarification("Which event?", "calendario", {"acao": "remover"}),
        )
        with self.assertRaises(RoutingError):
            await self.router.select(step, tools_for(step.path))

    async def test_unsupported_or_invalid_results_never_turn_into_a_tool(self) -> None:
        """Given the isolated intent model and a controlled transport,
        When the model returns an unsupported or invalid choice,
        Then no executable tool is produced.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L128-L146
        """
        text = "Are you OK?"
        good = {"path": "conversation.answer", "text": text}
        for record in [
            decision({"path": "tools.calendar", "text": text}),
            decision(dict(good, extra=True)),
            decision(dict(good, entities=["Paris"])),
            candidate({"text": "not JSON"}),
            candidate({"text": json.dumps({"steps": [good]})}, finish="MAX_TOKENS"),
            candidate({"functionCall": {"name": "consultar_clima", "args": {}}}),
        ]:
            with self.subTest(record=record), self.assertRaises(RoutingError):
                self.responses.append(record)
                await self.router.classify(text, ("tools.weather",))
        step = RouteStep("tools.weather", "weather?")
        call = {
            "functionCall": {
                "name": "consultar_clima",
                "args": {"local": "Paris", "dias_a_frente": 0},
            }
        }
        for record in [
            function("consultar_web", {"consulta": "Paris news"}),
            candidate(call, call),
            function("consultar_clima", {"local": "Paris", "dias_a_frente": True}),
            function("consultar_clima", {"local": "Paris", "dias_a_frente": 20}),
            candidate({"text": '{"tool":"consultar_clima"}'}),
            candidate(),
        ]:
            with self.subTest(record=record), self.assertRaises(RoutingError):
                self.responses.append(record)
                await self.router.select(step, tools_for(step.path))

    async def test_service_errors_report_safe_localized_diagnostics_and_the_selected_model(
        self,
    ) -> None:
        """Given the isolated intent model and a controlled transport,
        When the service rejects a request,
        Then the diagnostic is localized, sanitized and identifies the selected model.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L148-L167
        """

        class Expired:
            async def token(self):
                raise CloudAuthError("secret header value")

        for code, key in (
            (403, "gemini.permission"),
            (404, "gemini.unknown_model"),
            (429, "gemini.quota"),
            (504, "gemini.unavailable"),
            ("timeout", "gemini.timeout"),
            ("login", "gemini.login"),
        ):

            def fail(request):
                if code == "timeout":
                    raise httpx.ReadTimeout("secret header value", request=request)
                return httpx.Response(code, text="secret header value")

            client = VertexClient(
                "test-project",
                "configured-router",
                Expired() if code == "login" else Token(),
                httpx.MockTransport(fail),
            )
            with (
                self.subTest(code=code),
                self.assertRaises(RouterUnavailable) as raised,
            ):
                await GeminiIntentRouter(client, "en").classify("Hello", [])
            self.assertEqual(
                str(raised.exception),
                message(key, spoken=True, model="configured-router"),
            )
            self.assertNotIn("secret", str(raised.exception))
            await client.aclose()

    async def test_cancel_interrupts_an_inflight_request(self) -> None:
        """Given the isolated intent model and a controlled transport,
        When classification is cancelled in flight,
        Then the transport request is interrupted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L169-L186
        """
        entered, closed = asyncio.Event(), asyncio.Event()

        async def respond(request):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        router = GeminiIntentRouter(
            VertexClient(
                "test-project", "routing-model", Token(), httpx.MockTransport(respond)
            ),
            "en",
        )
        task = asyncio.create_task(router.classify("hi", []))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())
        await router.aclose()
