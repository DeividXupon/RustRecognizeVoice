"""The LLM adapter exchanges read-only routing decisions using isolated Vertex HTTP requests."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import create_autospec, patch

import httpx
from jsonschema import Draft202012Validator

from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.router import GeminiIntentRouter
from xupon.bootstrap.providers import ProviderSettings
from xupon.bootstrap.router import build_router
from xupon.conversation.routing.catalogue import GAME_PATH, ROUTE_DESCRIPTIONS, tools_for, validate_call
from xupon.conversation.routing.contracts import (
    Clarification, IntentRouter, RouteStep, RouterUnavailable, RoutingError, ToolSpec, validate_steps,
)
from xupon.adapters.auth.google.credentials import CloudAuthError
from xupon.bootstrap.regional import message
from xupon.conversation.tools import ToolCall


class Token:
    async def token(self):
        return "synthetic-token"


def candidate(*parts, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"parts": list(parts)}}]}


def decision(*steps):
    return candidate({"text": json.dumps({"steps": list(steps)}, ensure_ascii=False)})


def function(name, arguments):
    return candidate({"functionCall": {"name": name, "args": arguments, "id": "call-1"}})


class RouterHTTPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.responses = []
        self.requests = []

        async def respond(request):
            self.assertEqual(request.url.host, "aiplatform.googleapis.com")
            self.assertIn("gemini-3.5-flash-lite:generateContent", request.url.path)
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json=self.responses.pop(0))
        self.router = GeminiIntentRouter(VertexClient("test-project", "gemini-3.5-flash-lite", Token(),
                                                     httpx.MockTransport(respond)), "pt-BR")

    async def asyncTearDown(self):
        await self.router.aclose()

    async def test_connection_pool_is_reused_and_closed_with_the_router(self):
        real_factory = httpx.AsyncClient
        self.responses.extend([decision({"path": "conversation.answer", "text": "Hi"})] * 2)
        with patch("xupon.adapters.intent_routing.gemini.client.httpx.AsyncClient", wraps=real_factory) as factory:
            for _ in range(2):
                await self.router.classify("Hi", [])
            factory.assert_called_once()
            await self.router.aclose()
            with self.assertRaises(RoutingError):
                await self.router.classify("Hi", [])
            factory.assert_called_once()

    async def test_complete_route_has_a_single_call_no_conversation_and_no_tools(self):
        text = "Veja o clima e abra meu jogo"
        self.responses.append(decision({"path": "tools.weather", "text": "Veja o clima"},
                                       {"path": GAME_PATH, "text": "abra meu jogo"}))
        steps = await self.router.classify(text, ("tools.weather", GAME_PATH))
        self.assertEqual(steps, (RouteStep("tools.weather", "Veja o clima"), RouteStep(GAME_PATH, "abra meu jogo")))
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        self.assertNotIn("tools", request)
        values = json.loads(request["contents"][0]["parts"][0]["text"])
        self.assertEqual(values, {"utterance": text, "speech_language": "pt-BR"})
        self.assertNotIn("tools.calendar", json.dumps(request["generationConfig"]))

    async def test_context_pass_sends_only_last_two_structured_records(self):
        text = "E a de amanhã?"
        self.responses.extend([decision({"path": "needs_context", "text": text}),
                               decision({"path": "tools.weather", "text": text})])
        self.assertEqual((await self.router.classify(text, ["tools.weather"]))[0].path, "needs_context")
        records = [{"path": "old"}, {"path": "tools.weather", "entities": {"local": "Paris"}},
                   {"path": "tools.weather", "outcome": "completed"}]
        self.assertEqual((await self.router.classify(text, ["tools.weather"], records))[0].path, "tools.weather")
        values = json.loads(self.requests[-1]["contents"][0]["parts"][0]["text"])
        self.assertEqual(values["recent_records"], records[-2:])

    async def test_pending_resume_requires_matching_structured_evidence(self):
        text = "Majora"
        continuation = decision({"path": GAME_PATH, "text": text, "resumes_pending": True})
        self.responses.extend([continuation, continuation, continuation])
        with self.assertRaises(RoutingError):
            await self.router.classify(text, [GAME_PATH])
        with self.assertRaises(RoutingError):
            await self.router.classify(text, [GAME_PATH], [{"path": "tools.weather", "outcome": "pending"}])
        steps = await self.router.classify(text, [GAME_PATH], [{"path": GAME_PATH, "outcome": "pending"}])
        self.assertTrue(steps[0].resumes_pending)

    async def test_argument_binding_discloses_only_this_branch_and_accepts_one_native_call(self):
        step = RouteStep(GAME_PATH, "Start Majora on the computer")
        args = {"jogo": "majora", "destino": "pc"}
        self.responses.append(function("play_tv", args))
        self.assertEqual(await self.router.select(step, tools_for(step.path)), ToolCall("play_tv", args, "call-1"))
        payload = self.requests[0]
        names = payload["toolConfig"]["functionCallingConfig"]["allowedFunctionNames"]
        self.assertEqual(names, ["play_tv", "clarify_play_tv"])
        functions = payload["tools"][0]["functionDeclarations"]
        self.assertEqual([item["name"] for item in functions], names)
        self.assertFalse(functions[0]["parametersJsonSchema"]["additionalProperties"])
        self.assertNotIn("tools.calendar", json.dumps(payload))
        self.assertNotIn("recent_records", payload["contents"][0]["parts"][0]["text"])

    async def test_missing_slot_preserves_validated_known_arguments(self):
        step = RouteStep(GAME_PATH, "Open my game on PC")
        self.responses.extend([function("clarify_play_tv", {"question": "Which game?", "known_arguments": {"destino": "pc"}}),
                               function("clarify_play_tv", {"question": "Which game?", "known_arguments": {"hidden": "secret"}})])
        self.assertEqual(await self.router.select(step, tools_for(step.path)), Clarification("Which game?", "play_tv", {"destino": "pc"}))
        with self.assertRaises(RoutingError):
            await self.router.select(step, tools_for(step.path))

    async def test_unsupported_or_invalid_results_never_turn_into_a_tool(self):
        text = "Are you OK?"
        good = {"path": "conversation.answer", "text": text}
        for record in [decision({"path": "tools.calendar", "text": text}), decision(dict(good, extra=True)),
                       decision(dict(good, entities=["Paris"])), candidate({"text": "not JSON"}),
                       candidate({"text": json.dumps({"steps": [good]})}, finish="MAX_TOKENS"),
                       candidate({"functionCall": {"name": "play_tv", "args": {}}})]:
            with self.subTest(record=record), self.assertRaises(RoutingError):
                self.responses.append(record)
                await self.router.classify(text, ("tools.weather",))
        step = RouteStep("tools.weather", "weather?")
        call = {"functionCall": {"name": "consultar_clima", "args": {"local": "Paris", "dias_a_frente": 0}}}
        for record in [function("play_tv", {"jogo": "majora", "destino": "pc"}), candidate(call, call),
                       function("consultar_clima", {"local": "Paris", "dias_a_frente": True}),
                       function("consultar_clima", {"local": "Paris", "dias_a_frente": 20}),
                       candidate({"text": '{"tool":"consultar_clima"}'}), candidate()]:
            with self.subTest(record=record), self.assertRaises(RoutingError):
                self.responses.append(record)
                await self.router.select(step, tools_for(step.path))

    async def test_service_errors_report_safe_localized_diagnostics_and_the_selected_model(self):
        class Expired:
            async def token(self):
                raise CloudAuthError("secret header value")

        for code, key in ((403, "gemini.permission"), (404, "gemini.unknown_model"),
                          (429, "gemini.quota"), (504, "gemini.unavailable"),
                          ("timeout", "gemini.timeout"), ("login", "gemini.login")):
            def fail(request):
                if code == "timeout":
                    raise httpx.ReadTimeout("secret header value", request=request)
                return httpx.Response(code, text="secret header value")

            client = VertexClient("test-project", "configured-router", Expired() if code == "login" else Token(),
                                  httpx.MockTransport(fail))
            with self.subTest(code=code), self.assertRaises(RouterUnavailable) as raised:
                await GeminiIntentRouter(client, "en").classify("Hello", [])
            self.assertEqual(str(raised.exception), message(key, spoken=True, model="configured-router"))
            self.assertNotIn("secret", str(raised.exception))
            await client.aclose()

    async def test_cancel_interrupts_an_inflight_request(self):
        entered, closed = asyncio.Event(), asyncio.Event()

        async def respond(request):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()

        router = GeminiIntentRouter(VertexClient("test-project", "routing-model", Token(), httpx.MockTransport(respond)), "en")
        task = asyncio.create_task(router.classify("hi", []))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())
        await router.aclose()


class RoutingContractsTests(unittest.TestCase):
    def test_source_alignment_preserves_negation_in_english_and_portuguese(self):
        for source, dropped in [("don't turn on the light", "turn on the light"),
                                ("não ligue a luz", "ligue a luz"), ("Como ligar o PC?", "ligar o PC"),
                                ("turn it on?", "turn it")]:
            with self.subTest(source=source), self.assertRaises(RoutingError):
                validate_steps(source, [RouteStep("conversation.answer", dropped)], [])
        text = "Tell me about Paris"
        step = RouteStep("conversation.answer", text, entities=("Paris",))
        self.assertEqual(validate_steps(text, [step], []), (step,))

    def test_canonical_catalog_has_closed_json_objects_and_mcp_names(self):
        for path in ROUTE_DESCRIPTIONS:
            for spec in tools_for(path):
                descriptor = spec.as_mcp()
                self.assertEqual(set(descriptor), {"name", "description", "inputSchema"})
                Draft202012Validator.check_schema(descriptor["inputSchema"])
                self.assertFalse(descriptor["inputSchema"]["additionalProperties"])
        result_schema = {"type": "object", "properties": {"on": {"type": "boolean"}}, "required": ["on"]}
        extension = ToolSpec("light", "Set room light", {"type": "object"}, result_schema)
        self.assertEqual(extension.as_mcp()["outputSchema"], result_schema)
        with self.assertRaisesRegex(ValueError, "object at the root"):
            ToolSpec("light", "Set room light", {"type": "object"}, {"type": "boolean"}).as_mcp()
        with self.assertRaises(RoutingError):
            validate_call(ToolCall("fake", {}), ())
        with self.assertRaises(RoutingError):
            validate_call(ToolCall("calendario", {"acao": "criar_lote", "eventos": [{"data": "2026-11-26", "extra": 1}]}),
                          tools_for("tools.calendar"))

    def test_old_installations_receive_defaults_and_environment_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "providers.json").write_text('{"llm":"gemini"}')
            self.assertEqual(ProviderSettings.load(path, {}).router_model, "gemini-3.5-flash-lite")
            (path / "providers.json").write_text('{"router":"local","router_model":"model-a"}')
            settings = ProviderSettings.load(path, {"XUPON_ROUTER_PROVIDER": "gemini", "XUPON_ROUTER_MODEL": "model-b"})
            self.assertEqual((settings.router, settings.router_model), ("gemini", "model-b"))
            self.assertEqual(settings.llm, "gemini")
        with patch("xupon.adapters.auth.google.credentials.get_google_auth", side_effect=AssertionError("credentials loaded")):
            with self.assertRaisesRegex(ValueError, "differ"):
                build_router("test-project", settings=ProviderSettings(router_model="gemini-3.1-flash-lite"))
            selected = []
            offline = create_autospec(IntentRouter, instance=True)
            def local(project: str | None, configuration: ProviderSettings) -> IntentRouter:
                selected.append((project, configuration.router_model, configuration.llm))
                return offline
            config = ProviderSettings(router="offline", router_model="classifier")
            self.assertIs(build_router(None, settings=config, factories={"offline": local}), offline)
            self.assertEqual(selected, [(None, "classifier", "gemini")])
            with self.assertRaisesRegex(ValueError, "Unknown"):
                build_router("test-project", settings=ProviderSettings(router="unknown"))
