"""Exercise the Chat Completions routing adapters with synthetic responses."""

import json
import unittest
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

import httpx

from tests.support.structured_weather import weather_output
from xupon.adapters.intent_routing.groq.router import GroqIntentRouter
from xupon.adapters.intent_routing.openai.router import OpenAIIntentRouter
from xupon.adapters.intent_routing.openrouter.router import OpenRouterIntentRouter
from xupon.bootstrap.providers import ProviderSettings, ReplyOptions
from xupon.bootstrap.regional import message
from xupon.bootstrap.routed_replies import WriterBinding, routed_replies
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import (
    Clarification,
    RouteStep,
    RouterUnavailable,
    RoutingError,
)
from xupon.conversation.tools import ToolCall
from xupon.storage.provider_details import failure_response
from xupon.storage import configuration

PROVIDERS = (
    (
        GroqIntentRouter,
        "groq",
        "openai/gpt-oss-20b",
        "https://api.groq.com/openai/v1/chat/completions",
    ),
    (
        OpenAIIntentRouter,
        "openai",
        "gpt-5.4-nano",
        "https://api.openai.com/v1/chat/completions",
    ),
    (
        OpenRouterIntentRouter,
        "openrouter",
        "baidu/ernie-5.5-flash-preview:free",
        "https://openrouter.ai/api/v1/chat/completions",
    ),
)
WEATHER = ("tools.weather",)
UTTERANCE = "Como está o tempo em Lisboa?"
WEATHER_ARGUMENTS: dict[str, object] = {"local": "Lisboa", "dias_a_frente": 0}


def completion(finish_reason: str, **fields: object) -> httpx.Response:
    """Return a synthetic response with one complete message and token counts."""
    return httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": finish_reason, "message": fields}],
            "usage": {
                "prompt_tokens": 70,
                "completion_tokens": 30,
                "total_tokens": 100,
                "unused": UTTERANCE,
            },
        },
    )


def function(name: str, arguments: dict[str, object]) -> dict[str, object]:
    """Encode a synthetic native call in the API response format."""
    return {
        "type": "function",
        "id": "fixture-call",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class ChatCompletionsRouterTests(unittest.IsolatedAsyncioTestCase):
    """Verify transport, evidence, selection and failure at the provider boundaries."""

    async def test_configured_provider_handles_portuguese_weather_turn(self) -> None:
        """Given a configured intent provider and a synthetic weather service,
        When a Portuguese weather request goes through production composition,
        Then the selected route dispatches one validated forecast and passes its result to the writer.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        result = {"temperature": 18}
        answer = "Agora faz 18 graus em Lisboa."
        for _, provider, model, endpoint in PROVIDERS:
            with self.subTest(provider=provider):
                operations: list[str] = []

                def respond(request: httpx.Request) -> httpx.Response:
                    """Supply a result through each structured weather stage."""
                    self.assertEqual(str(request.url), endpoint)
                    body = json.loads(request.content)
                    self.assertEqual(body["model"], model)
                    evidence = json.loads(body["messages"][1]["content"])
                    self.assertEqual(evidence["original_message"], UTTERANCE)
                    operation = body["response_format"]["json_schema"]["name"]
                    operations.append(operation)
                    if operation == "decide_policy":
                        self.assertEqual(evidence["speech_language"], "pt-BR")
                    return completion(
                        "stop",
                        content=json.dumps(
                            weather_output(operation, UTTERANCE, WEATHER_ARGUMENTS)
                        ),
                    )

                async def write(*_: object) -> AsyncGenerator[str, None]:
                    """Return the fixture's spoken description of the forecast."""
                    yield answer

                weather = Mock(forecast=AsyncMock(return_value=result))
                writer = Mock(write=Mock(side_effect=write), aclose=AsyncMock())
                client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
                self.addAsyncCleanup(client.aclose)
                settings = ProviderSettings(router=provider)
                options = ReplyOptions(None, False, None, weather, None, None, settings)
                with (
                    patch.dict(
                        "os.environ",
                        {
                            f"{provider.upper()}_API_KEY": "fixture-env-key",
                            "XUPON_SPEECH_LANGUAGE": "pt-BR",
                        },
                    ),
                    patch("httpx.AsyncClient", return_value=client),
                ):
                    async with aclosing(
                        routed_replies(options, lambda _: WriterBinding(writer))
                    ) as replies:
                        output = [part async for part in replies.stream(UTTERANCE)]

                self.assertEqual(
                    operations,
                    [
                        "understand_intent",
                        "decide_policy",
                        "evaluate_result",
                        "evaluate_result",
                    ],
                )
                weather.forecast.assert_awaited_once_with(
                    {**WEATHER_ARGUMENTS, "pais": ""}
                )
                writer.write.assert_called_once()
                request, history, evidence = writer.write.call_args.args
                self.assertEqual(request, UTTERANCE)
                self.assertFalse(history)
                self.assertEqual(evidence["outcomes"][0]["data"], result)
                self.assertEqual(output[-1], answer)

    async def test_route_and_select_use_separate_requests(self) -> None:
        """Given a Portuguese weather request and eligible context,
        When each adapter classifies and selects a tool,
        Then it makes a JSON Schema request and a branch-local native function request.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        for adapter, provider, model, endpoint in PROVIDERS:
            with (
                self.subTest(provider=provider),
                patch.dict(
                    "os.environ", {f"{provider.upper()}_API_KEY": "fixture-env-key"}
                ),
                patch("xupon.storage.telemetry.active", return_value=object()),
                patch("xupon.storage.telemetry.record_provider") as record,
            ):
                requests: list[dict[str, object]] = []

                def respond(request: httpx.Request) -> httpx.Response:
                    """Record a request and return the snapshot for that operation."""
                    self.assertEqual(str(request.url), endpoint)
                    self.assertEqual(
                        request.headers["Authorization"], "Bearer fixture-env-key"
                    )
                    body = json.loads(request.content)
                    requests.append(body)
                    if len(requests) == 1:
                        return completion(
                            "stop",
                            content=json.dumps(
                                {"steps": [{"path": WEATHER[0], "text": UTTERANCE}]}
                            ),
                        )
                    return completion(
                        "tool_calls",
                        tool_calls=[function("consultar_clima", WEATHER_ARGUMENTS)],
                    )

                router = adapter(model, "pt-BR", httpx.MockTransport(respond))
                self.addAsyncCleanup(router.aclose)
                context = ({"path": "conversation.answer", "entities": ["Portugal"]},)
                steps = await router.classify(UTTERANCE, WEATHER, context)
                decision = await router.select(steps[0], tools_for(WEATHER[0]), context)
                self.assertEqual(steps, (RouteStep(WEATHER[0], UTTERANCE),))
                self.assertEqual(
                    decision,
                    ToolCall("consultar_clima", WEATHER_ARGUMENTS, "fixture-call"),
                )
                classify, select = requests
                for body in requests:
                    self.assertEqual(body.get("model"), model)
                    evidence = json.loads(body["messages"][1]["content"])
                    self.assertEqual(
                        evidence,
                        {
                            "utterance": UTTERANCE,
                            "speech_language": "pt-BR",
                            "recent_records": list(context),
                        },
                    )
                    if provider in ("groq", "openai"):
                        self.assertIn("max_completion_tokens", body)
                        self.assertNotIn("provider", body)
                    else:
                        self.assertEqual(
                            body.get("provider"), {"require_parameters": True}
                        )
                        self.assertIn("max_tokens", body)
                self.assertEqual(classify["response_format"]["type"], "json_schema")
                self.assertNotIn("tools", classify)
                self.assertNotIn("response_format", select)
                self.assertEqual(select.get("tool_choice"), "required")
                self.assertEqual(
                    [tool["function"]["name"] for tool in select["tools"]],
                    ["consultar_clima", "clarify_consultar_clima"],
                )
                self.assertNotIn(UTTERANCE, str(record.call_args_list))
                self.assertNotIn("Lisboa", str(record.call_args_list))
                self.assertNotIn("fixture-env-key", str(record.call_args_list))
                self.assertEqual(record.call_count, 2)
                for operation, call in zip(
                    ("classify", "select"), record.call_args_list, strict=True
                ):
                    self.assertEqual(call.args[:3], (provider, "routing", model))
                    diagnostics = call.kwargs["diagnostics"]
                    self.assertEqual(diagnostics["operation"], operation)
                    self.assertEqual(diagnostics["response"]["http_status"], 200)
                    self.assertEqual(
                        diagnostics["response"]["body"]["usage"],
                        {
                            "prompt_tokens": 70,
                            "completion_tokens": 30,
                            "total_tokens": 100,
                        },
                    )
                    self.assertEqual(
                        call.args[7],
                        {
                            "promptTokenCount": 70,
                            "candidatesTokenCount": 30,
                            "totalTokenCount": 100,
                        },
                    )

    async def test_select_validates_single_call_and_preserves_clarification(
        self,
    ) -> None:
        """Given a branch accepting a city argument,
        When a provider asks for the city or produces an invalid tool response,
        Then only a valid tool or clarification is accepted.

        Source: docs/engineering/intent-routing.md#add-a-capability
        """
        good = function("clarify_consultar_clima", {"question": "Qual cidade?"})
        for adapter, provider, model, _ in PROVIDERS:
            with (
                self.subTest(provider=provider),
                patch.dict(
                    "os.environ", {f"{provider.upper()}_API_KEY": "fixture-key"}
                ),
            ):
                candidates = iter(
                    (
                        [good],
                        [good, good],
                        [function("unknown_tool", {})],
                        [
                            function(
                                "consultar_clima", {**WEATHER_ARGUMENTS, "local": 42}
                            )
                        ],
                    )
                )
                router = adapter(
                    model,
                    "pt-BR",
                    httpx.MockTransport(
                        lambda _: completion("tool_calls", tool_calls=next(candidates))
                    ),
                )
                self.addAsyncCleanup(router.aclose)
                step = RouteStep(WEATHER[0], "Como está o tempo?")
                tools = tools_for(WEATHER[0])
                self.assertEqual(
                    await router.select(step, tools),
                    Clarification("Qual cidade?", "consultar_clima"),
                )
                for _ in range(3):
                    with self.assertRaises(RoutingError):
                        await router.select(step, tools)

    async def test_saved_key_and_rate_limit_preserve_the_error_body(self) -> None:
        """Given a saved key and a service rate-limit rejection,
        When each router sends a request,
        Then it sends the key and retains the error body with credentials masked.

        Source: docs/engineering/providers.md#change-the-recognizer-writer-or-router
        """
        with TemporaryDirectory() as private:
            key_path = Path(private) / "api-key"
            key_path.write_text("fixture-saved-key\n", encoding="utf-8")
            for adapter, provider, model, _ in PROVIDERS:
                with (
                    self.subTest(provider=provider),
                    patch.dict("os.environ", {f"{provider.upper()}_API_KEY": ""}),
                    patch.object(
                        configuration, f"{provider.upper()}_API_KEY_FILE", key_path
                    ),
                ):

                    def reject(request: httpx.Request) -> httpx.Response:
                        """Return an upstream reason, request ID and reflected credential."""
                        self.assertEqual(
                            request.headers["Authorization"], "Bearer fixture-saved-key"
                        )
                        return httpx.Response(
                            429,
                            headers={"Retry-After": "3"},
                            json={
                                "error": {
                                    "message": "Upstream quota exhausted",
                                    "request_id": "fixture-42",
                                    "api_key": "fixture-saved-key",
                                }
                            },
                        )

                    router = adapter(model, "pt-BR", httpx.MockTransport(reject))
                    self.addAsyncCleanup(router.aclose)
                    with self.assertRaises(RouterUnavailable) as error:
                        await router.classify(UTTERANCE, WEATHER)
                    reason = f"{provider}.rate_limited"
                    self.assertEqual(str(error.exception), message(reason, spoken=True))
                    self.assertEqual(
                        failure_response(error.exception),
                        {
                            "reason": reason,
                            "http_status": 429,
                            "retry_after_s": 3,
                            "body": {
                                "error": {
                                    "message": "Upstream quota exhausted",
                                    "request_id": "fixture-42",
                                    "api_key": "[REDACTED]",
                                }
                            },
                        },
                    )
                    self.assertNotIn(UTTERANCE, repr(error.exception.__cause__))

    async def test_rejects_missing_key_and_incomplete_classification(self) -> None:
        """Given a missing credential or truncated decision,
        When each router attempts classification,
        Then it reports missing authentication locally and rejects incomplete replies.

        Source: docs/engineering/intent-routing.md#follow-a-request
        """
        with TemporaryDirectory() as private:
            for adapter, provider, model, _ in PROVIDERS:
                env_name = f"{provider.upper()}_API_KEY"
                with (
                    self.subTest(provider=provider),
                    patch.dict("os.environ", {env_name: ""}),
                    patch.object(
                        configuration, f"{env_name}_FILE", Path(private) / "missing"
                    ),
                ):
                    requests: list[httpx.Request] = []

                    def truncated(request: httpx.Request) -> httpx.Response:
                        """Return an otherwise valid-looking decision marked as truncated."""
                        requests.append(request)
                        return completion(
                            "length",
                            content=json.dumps(
                                {"steps": [{"path": WEATHER[0], "text": UTTERANCE}]}
                            ),
                        )

                    router = adapter(model, "pt-BR", httpx.MockTransport(truncated))
                    self.addAsyncCleanup(router.aclose)
                    with self.assertRaises(RouterUnavailable) as error:
                        await router.classify(UTTERANCE, WEATHER)
                    self.assertEqual(
                        str(error.exception), message(f"{provider}.auth", spoken=True)
                    )
                    self.assertEqual(requests, [])
                    with patch.dict("os.environ", {env_name: "fixture-env-key"}):
                        with self.assertRaises(RoutingError):
                            await router.classify(UTTERANCE, WEATHER)
                    self.assertEqual(len(requests), 1)
