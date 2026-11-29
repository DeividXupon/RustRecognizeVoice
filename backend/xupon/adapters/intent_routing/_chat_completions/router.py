"""Translate Chat Completions responses into the shared intent-routing contract."""

import asyncio
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import httpx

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
from xupon.storage.spans import provider_attempt

# Allow room for reasoning tokens and multi-request decisions in the same response.
COMPLETION_TOKEN_LIMIT = 4096
ERROR_KINDS = {
    400: "config",
    401: "auth",
    402: "billing",
    403: "auth",
    404: "config",
    408: "timeout",
    422: "config",
    429: "rate_limited",
    504: "timeout",
}


def api_key(provider: str, key_file: Path) -> str | None:
    """Read a bounded bearer credential, giving the environment precedence."""
    key = os.environ.get(f"{provider.upper()}_API_KEY")
    if not key:
        try:
            with key_file.open(encoding="utf-8") as source:
                key = source.read(4097)
        except (OSError, UnicodeError):
            return None
    key = key.strip()
    return key if re.fullmatch(r"[!-~]{1,4096}", key) else None


@dataclass
class _Usage:
    """Keep numeric usage local to an individual provider attempt."""

    last_usage: dict[str, int] | None = None


class ChatCompletionsIntentRouter:
    """Send classification and branch-local selection as independent requests."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None,
        *,
        provider: str,
        url: str,
        key_file: Path,
        request_options: Mapping[str, object],
    ) -> None:
        """Bind a provider endpoint and connect lazily on the first intent request."""
        self.model = model
        self.language = language
        self._provider = provider
        self._url = url
        self._key_file = key_file
        self._request_options = request_options
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(20, connect=5), transport=transport
        )

    def _unavailable(self, kind: str) -> NoReturn:
        """Report a localized reason without attaching the remote error."""
        raise RouterUnavailable(
            message(f"{self._provider}.{kind}", spoken=True)
        ) from None

    def _api_key(self) -> str:
        """Read a required bearer key from the environment or private dashboard file."""
        key = api_key(self._provider, self._key_file)
        if not key:
            self._unavailable("auth")
        return key

    def _request(
        self, instruction: str, text: str, context: RouteContext
    ) -> dict[str, object]:
        """Send only the operation instructions and shared bounded routing evidence."""
        return {
            **self._request_options,
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {
                    "role": "user",
                    "content": evidence_json(text, self.language, context),
                },
            ],
        }

    def _completion_error(self, error: object) -> NoReturn:
        """Recognize a status inside an HTTP 200 without exposing its message."""
        code: object = error.get("code") if isinstance(error, dict) else None
        self._unavailable(
            ERROR_KINDS.get(code, "unavailable") if type(code) is int else "unavailable"
        )

    async def _complete(
        self, payload: dict[str, object], finish_reason: str, usage: _Usage
    ) -> dict[str, object]:
        """Require one complete candidate and keep only standard numeric token totals."""
        if self._client.is_closed:
            raise RoutingError("Intent router is closed")
        headers = {"Authorization": f"Bearer {self._api_key()}"}
        try:
            async with (
                asyncio.timeout(25),
                self._client.stream(
                    "POST", self._url, json=payload, headers=headers
                ) as response,
            ):
                if response.status_code != 200:
                    self._unavailable(
                        ERROR_KINDS.get(response.status_code, "unavailable")
                    )
                data: object = json.loads(await response.aread())
        except (TimeoutError, httpx.TimeoutException):
            self._unavailable("timeout")
        except httpx.HTTPError:
            self._unavailable("unavailable")
        except (ValueError, RecursionError):
            raise RoutingError("Invalid intent provider response") from None
        if not isinstance(data, dict):
            raise RoutingError("Invalid intent provider response")
        if error := data.get("error"):
            self._completion_error(error)
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise RoutingError("Expected one routing candidate")
        choice = choices[0]
        if isinstance(choice, dict) and (error := choice.get("error")):
            self._completion_error(error)
        if (
            not isinstance(choice, dict)
            or choice.get("finish_reason") != finish_reason
            or not isinstance(reply := choice.get("message"), dict)
        ):
            raise RoutingError("Incomplete routing candidate")
        counts = data.get("usage")
        usage.last_usage = {
            label: count
            for field, label in (
                ("prompt_tokens", "promptTokenCount"),
                ("completion_tokens", "candidatesTokenCount"),
                ("total_tokens", "totalTokenCount"),
            )
            if isinstance(counts, dict)
            and type(count := counts.get(field)) is int
            and count >= 0
        }
        return reply

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Request a JSON route decision and validate it against the enabled paths."""
        usage = _Usage()
        with provider_attempt(self._provider, "routing", self.model, owner=usage):
            instruction, schema = classification_request(routes)
            payload = self._request(instruction, text, context)
            # Optional fields in the shared schema are checked by the local validator.
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "route_decision",
                    "schema": schema,
                    "strict": False,
                },
            }
            reply = await self._complete(payload, "stop", usage)
            if reply.get("tool_calls") or not isinstance(
                encoded := reply.get("content"), str
            ):
                raise RoutingError("Expected a structured route decision")
            return route_decision(encoded, schema, text, routes, context)

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Require a single native call and validate its arguments within the branch."""
        usage = _Usage()
        with provider_attempt(self._provider, "routing", self.model, owner=usage):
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
            payload["tool_choice"] = "required"
            reply = await self._complete(payload, "tool_calls", usage)
            return tool_decision(_read_tool(reply.get("tool_calls")), tools)

    async def aclose(self) -> None:
        """Release the provider's connection pool."""
        await self._client.aclose()


def _read_tool(calls: object) -> ToolCall:
    """Decode one complete native function call before local branch validation."""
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
        raise RoutingError("Malformed native tool call")
    try:
        arguments: object = json.loads(encoded)
    except (ValueError, RecursionError):
        raise RoutingError("Invalid native tool arguments") from None
    if not isinstance(arguments, dict):
        raise RoutingError("Invalid native tool arguments")
    return ToolCall(name, arguments, identifier)
