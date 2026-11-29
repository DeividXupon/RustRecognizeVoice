"""Classify intent and select branch-local functions through Kilo Gateway."""

import asyncio
import json
from collections.abc import Sequence

import httpx

from xupon.adapters.llm.kilo import URL, api_key, http_error_key
from xupon.bootstrap.regional import message
from xupon.conversation.routing.contracts import (
    Clarification,
    RouteContext,
    RouteStep,
    RouterUnavailable,
    RoutingError,
    ToolSpec,
)
from xupon.conversation.routing.decisions import (
    classification_request,
    evidence_json,
    route_decision,
    selection_request,
    tool_decision,
)
from xupon.conversation.tools import ToolCall
from xupon.storage.spans import measure


class KiloIntentRouter:
    """Use a dedicated Kilo model for structured intent decisions."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Bind the selected model and a connection pool without opening a connection."""
        self.model = model
        self.language = language
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(20, connect=5), transport=transport
        )

    def _request(
        self, instruction: str, text: str, context: RouteContext
    ) -> dict[str, object]:
        """Build a single request containing only routing evidence and instructions."""
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {
                    "role": "user",
                    "content": evidence_json(text, self.language, context),
                },
            ],
            "max_tokens": 4096,
        }

    async def _complete(
        self, payload: dict[str, object], finish_reason: str
    ) -> dict[str, object]:
        """Require one complete candidate and sanitize errors from the gateway."""
        if self.client.is_closed:
            raise RoutingError("Intent router is closed")
        try:
            key = api_key()
        except ValueError:
            raise RouterUnavailable(message("kilo.auth", spoken=True)) from None
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        try:
            async with asyncio.timeout(25):
                response = await self.client.post(
                    URL, json=payload, headers=headers, follow_redirects=False
                )
                if response.status_code != 200:
                    raise RouterUnavailable(
                        message(http_error_key(response.status_code), spoken=True)
                    )
                data: object = response.json()
        except (TimeoutError, httpx.TimeoutException):
            raise RouterUnavailable(message("kilo.timeout", spoken=True)) from None
        except httpx.HTTPError:
            raise RouterUnavailable(message("kilo.unavailable", spoken=True)) from None
        except ValueError:
            raise RoutingError("Invalid Kilo routing response") from None
        if not isinstance(data, dict) or data.get("error"):
            raise RoutingError("Invalid Kilo routing response")
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise RoutingError("Expected one Kilo routing candidate")
        choice = choices[0]
        if (
            not isinstance(choice, dict)
            or choice.get("finish_reason") != finish_reason
            or not isinstance(reply := choice.get("message"), dict)
        ):
            raise RoutingError("Incomplete Kilo routing candidate")
        return reply

    @measure("kilo", "routing")
    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Request a JSON route decision and enforce the enabled-path schema locally."""
        instruction, schema = classification_request(routes)
        payload = self._request(instruction, text, context)
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "route_decision", "schema": schema},
        }
        reply = await self._complete(payload, "stop")
        encoded = reply.get("content")
        if reply.get("tool_calls") or not isinstance(encoded, str):
            raise RoutingError("Expected a structured route decision")
        return route_decision(encoded, schema, text, routes, context)

    @measure("kilo", "routing")
    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Require one native tool or clarification and validate its arguments."""
        instruction, specs = selection_request(tools, hints)
        payload = self._request(instruction, step.text, context)
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.input_schema,
                },
            }
            for spec in specs
        ]
        # Auto is supported by Kimi's reasoning endpoints. Only one declared call can pass.
        payload["tool_choice"] = "auto"
        payload["parallel_tool_calls"] = False
        reply = await self._complete(payload, "tool_calls")
        calls = reply.get("tool_calls")
        if not isinstance(calls, list) or len(calls) != 1:
            raise RoutingError("The router must select exactly one leaf function")
        raw = calls[0]
        if (
            not isinstance(raw, dict)
            or raw.get("type") != "function"
            or not isinstance(identifier := raw.get("id"), str)
            or not isinstance(function := raw.get("function"), dict)
            or not isinstance(name := function.get("name"), str)
            or not isinstance(encoded := function.get("arguments"), str)
        ):
            raise RoutingError("Malformed Kilo tool call")
        try:
            arguments: object = json.loads(encoded)
        except ValueError:
            raise RoutingError("Invalid Kilo tool arguments") from None
        if not isinstance(arguments, dict):
            raise RoutingError("Invalid Kilo tool arguments")
        return tool_decision(ToolCall(name, arguments, identifier), tools)

    async def aclose(self) -> None:
        """Release the intent router's dedicated connection pool."""
        await self.client.aclose()
