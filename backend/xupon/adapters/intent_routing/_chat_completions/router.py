"""Translate Chat Completions responses into the shared intent-routing contract."""

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn, Unpack

import httpx

from xupon.adapters.auth._bearer.credentials import api_key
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
from xupon.conversation.routing.recovery import (
    TranscriptRecovery,
    read_recovery,
    recovery_request,
)
from xupon.conversation.routing.structured_model import (
    structured_input,
    structured_result,
)
from xupon.conversation.tools import ToolCall
from xupon.storage.provider_details import (
    ProviderFailure,
    ProviderResponse,
    read_error_response,
    response_body,
)
from xupon.storage.spans import provider_attempt

# Allow room for reasoning tokens and multi-request decisions in the same response.
COMPLETION_TOKEN_LIMIT = 4096
USAGE_FIELDS = {
    "prompt_tokens": "promptTokenCount",
    "completion_tokens": "candidatesTokenCount",
    "total_tokens": "totalTokenCount",
}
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


@dataclass
class _Usage:
    """Keep token totals local to a single provider attempt."""

    counts: dict[str, int] = field(default_factory=dict)

    @property
    def last_usage(self) -> dict[str, int]:
        """Expose the counts using the labels used by the activity table."""
        return {USAGE_FIELDS[name]: count for name, count in self.counts.items()}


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

    def _unavailable(self, kind: str, **details: Unpack[ProviderResponse]) -> NoReturn:
        """Expose a localized error while retaining provider diagnostics separately."""
        reason = f"{self._provider}.{kind}"
        details["reason"] = reason
        raise RouterUnavailable(message(reason, spoken=True)) from ProviderFailure(
            details
        )

    def _api_key(self) -> str:
        """Read a required bearer key from the environment or private dashboard file."""
        key = api_key(self._provider, self._key_file)
        if not key:
            self._unavailable("auth")
        return key

    def _request(self, instruction: str, evidence: str) -> dict[str, object]:
        """Keep the system instruction separate from the encoded operation evidence."""
        return {
            **self._request_options,
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": evidence},
            ],
        }

    async def _http_error(self, response: httpx.Response) -> NoReturn:
        """Classify an unsuccessful status and retain the provider error body."""
        kind = ERROR_KINDS.get(response.status_code, "unavailable")
        details = await read_error_response(response)
        retry_after = response.headers.get("Retry-After", "").strip()
        if re.fullmatch(r"[0-9]{1,6}", retry_after):
            details["retry_after_s"] = int(retry_after)
        self._unavailable(kind, **details)

    def _completion_error(
        self, response: httpx.Response, raw: bytes, error: object
    ) -> NoReturn:
        """Keep provider errors sent within an HTTP 200 completion."""
        details = response_body(response, raw)
        code: object = error.get("code") if isinstance(error, dict) else None
        if type(code) is int and 400 <= code <= 599:
            details["provider_code"] = code
            self._unavailable(ERROR_KINDS.get(code, "unavailable"), **details)
        self._unavailable("unavailable", **details)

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
                    await self._http_error(response)
                raw = await response.aread()
                data: object = json.loads(raw)
        except (TimeoutError, httpx.TimeoutException):
            self._unavailable("timeout")
        except httpx.HTTPError:
            self._unavailable("unavailable")
        except (ValueError, RecursionError):
            raise RoutingError("Invalid intent provider response") from None
        if not isinstance(data, dict):
            raise RoutingError("Invalid intent provider response")
        if error := data.get("error"):
            self._completion_error(response, raw, error)
        raw_counts = data.get("usage")
        usage.counts = {
            name: count
            for name in USAGE_FIELDS
            if isinstance(raw_counts, dict)
            and type(count := raw_counts.get(name)) is int
            and count >= 0
        }
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise RoutingError("Expected one routing candidate")
        choice = choices[0]
        if isinstance(choice, dict) and (error := choice.get("error")):
            self._completion_error(response, raw, error)
        if (
            not isinstance(choice, dict)
            or choice.get("finish_reason") != finish_reason
            or not isinstance(reply := choice.get("message"), dict)
        ):
            raise RoutingError("Incomplete routing candidate")
        return reply

    async def _structured(
        self,
        instruction: str,
        schema: dict[str, object],
        name: str,
        evidence: str,
        usage: _Usage,
    ) -> str:
        """Return one complete JSON message with no native function call."""
        payload = self._request(instruction, evidence)
        # The shared schema allows optional fields. The local validator checks them.
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": name, "schema": schema, "strict": False},
        }
        reply = await self._complete(payload, "stop", usage)
        if reply.get("tool_calls") or not isinstance(
            encoded := reply.get("content"), str
        ):
            raise RoutingError("Expected a structured route decision")
        return encoded

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Run one structured request on the configured Chat Completions model."""
        evidence = structured_input(operation, payload)
        usage = _Usage()
        with provider_attempt(
            self._provider,
            "routing",
            self.model,
            owner=usage,
            operation=operation,
            include_failed_usage=True,
        ) as diagnostics:
            encoded = await self._structured(system, schema, operation, evidence, usage)
            diagnostics["response"] = _diagnostic("stop", usage.counts, {})
            return structured_result(encoded, schema)

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Request a JSON route decision and validate it against the enabled paths."""
        usage = _Usage()
        with provider_attempt(
            self._provider, "routing", self.model, owner=usage, operation="classify"
        ) as diagnostics:
            instruction, schema = classification_request(routes)
            encoded = await self._structured(
                instruction,
                schema,
                "route_decision",
                evidence_json(text, self.language, context),
                usage,
            )
            steps = route_decision(encoded, schema, text, routes, context)
            diagnostics["response"] = _diagnostic(
                "stop",
                usage.counts,
                {"content": {"steps": [{"path": step.path} for step in steps]}},
            )
            return steps

    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Request one minimal correction and classify the repaired request together."""
        usage = _Usage()
        with provider_attempt(
            self._provider,
            "routing",
            self.model,
            owner=usage,
            operation="recover_transcript",
        ) as diagnostics:
            instruction, schema = recovery_request(routes)
            encoded = await self._structured(
                instruction,
                schema,
                "transcript_recovery",
                evidence_json(text, self.language, context),
                usage,
            )
            recovery = read_recovery(encoded, text, routes, context)
            diagnostics["response"] = _diagnostic(
                "stop",
                usage.counts,
                {"content": {"correction_proposed": recovery is not None}},
            )
            return recovery

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Require a single native call and validate its arguments within the branch."""
        usage = _Usage()
        with provider_attempt(
            self._provider, "routing", self.model, owner=usage, operation="select"
        ) as diagnostics:
            instruction, specs = selection_request(tools, hints)
            payload = self._request(
                instruction, evidence_json(step, self.language, context)
            )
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
            call = _read_tool(reply.get("tool_calls"))
            decision = tool_decision(call, tools)
            diagnostics["response"] = _diagnostic(
                "tool_calls",
                usage.counts,
                {"tool_calls": [{"type": "function", "function": {"name": call.name}}]},
            )
            return decision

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


def _diagnostic(
    finish_reason: str, usage: dict[str, int], fields: dict[str, object]
) -> ProviderResponse:
    """Keep token counts and selected route or function names in the activity log."""
    body: dict[str, object] = {
        "choices": [{"finish_reason": finish_reason, "message": fields}]
    }
    if usage:
        body["usage"] = usage
    return {"http_status": 200, "body": body}
