"""Classify intent and select branch-local functions through Kilo Gateway."""

import asyncio
import json
import re
from collections.abc import Mapping, Sequence

import httpx

from xupon.adapters.llm.kilo import (
    URL,
    api_key,
    completion_diagnostic,
    error_diagnostic,
    response_failure,
    token_usage,
)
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
    ModelUsage,
    structured_input,
    structured_result,
)
from xupon.conversation.tools import ToolCall
from xupon.storage.configuration import DEFAULT_KILO_ROUTER_MODEL
from xupon.storage.provider_details import (
    ProviderDetails,
    ProviderFailure,
    response_body,
)
from xupon.storage.spans import provider_attempt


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

    def _request(self, instruction: str, evidence: str) -> dict[str, object]:
        """Build a request with separate operation evidence and instructions."""
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": evidence},
            ],
            "max_tokens": 4096,
        }

    async def _complete(
        self,
        payload: dict[str, object],
        finish_reason: str,
        diagnostics: ProviderDetails,
        usage: ModelUsage | None = None,
    ) -> tuple[dict[str, object], dict[str, int]]:
        """Require one complete candidate and record gateway failure evidence."""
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
                    failure = await response_failure(response)
                    raise RouterUnavailable(
                        message(failure.response["reason"], spoken=True)
                    ) from failure
                diagnostics["response"] = {"http_status": 200}
                data: object = response.json()
        except (TimeoutError, httpx.TimeoutException):
            raise RouterUnavailable(
                message("kilo.timeout", spoken=True)
            ) from ProviderFailure({"reason": "kilo.timeout"})
        except httpx.HTTPError:
            raise RouterUnavailable(
                message("kilo.unavailable", spoken=True)
            ) from ProviderFailure({"reason": "kilo.unavailable"})
        except (ValueError, RecursionError):
            raise RoutingError("Invalid Kilo routing response") from None
        if not isinstance(data, dict):
            raise RoutingError("Invalid Kilo routing response")
        if error := data.get("error"):
            failure = error_diagnostic(response_body(response, response.content), error)
            raise RouterUnavailable(
                message(failure.response["reason"], spoken=True)
            ) from failure
        counts = token_usage(data.get("usage"))
        if usage is not None:
            usage.last_usage = {
                label: counts[field]
                for field, label in (
                    ("prompt_tokens", "promptTokenCount"),
                    ("completion_tokens", "candidatesTokenCount"),
                    ("total_tokens", "totalTokenCount"),
                )
                if field in counts
            }
        choices = data.get("choices")
        validation: dict[str, object] = {"expected_candidate_count": 1}
        diagnostics["response"]["validation"] = validation
        if isinstance(choices, list):
            validation["candidate_count"] = len(choices)
        if not isinstance(choices, list) or len(choices) != 1:
            raise RoutingError("Expected one Kilo routing candidate")
        choice = choices[0]
        if isinstance(choice, dict) and (error := choice.get("error")):
            failure = error_diagnostic(response_body(response, response.content), error)
            raise RouterUnavailable(
                message(failure.response["reason"], spoken=True)
            ) from failure
        actual = choice.get("finish_reason") if isinstance(choice, dict) else None
        validation["expected_finish_reason"] = finish_reason
        if isinstance(actual, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", actual):
            validation["finish_reason"] = actual
        if (
            not isinstance(choice, dict)
            or choice.get("finish_reason") != finish_reason
            or not isinstance(reply := choice.get("message"), dict)
        ):
            raise RoutingError("Incomplete Kilo routing candidate")
        return reply, counts

    async def _structured(
        self,
        instruction: str,
        schema: dict[str, object],
        name: str,
        evidence: str,
        diagnostics: ProviderDetails,
        usage: ModelUsage | None = None,
    ) -> tuple[str, dict[str, int]]:
        """Return one complete JSON message with no native function call."""
        payload = self._request(instruction, evidence)
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": name, "schema": schema},
        }
        reply, counts = await self._complete(payload, "stop", diagnostics, usage)
        encoded = reply.get("content")
        if reply.get("tool_calls") or not isinstance(encoded, str):
            raise RoutingError("Expected a structured route decision")
        return encoded, counts

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Run one structured request through the configured Kilo model."""
        evidence = structured_input(operation, payload)
        usage = ModelUsage()
        with provider_attempt(
            "kilo",
            "routing",
            self.model,
            owner=usage,
            operation=operation,
            include_failed_usage=True,
        ) as diagnostics:
            encoded, counts = await self._structured(
                system, schema, operation, evidence, diagnostics, usage
            )
            diagnostics["response"] = completion_diagnostic("stop", counts)
            return structured_result(encoded, schema)

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Request a JSON route decision and enforce the enabled-path schema locally."""
        with provider_attempt(
            "kilo", "routing", self.model, operation="classify"
        ) as diagnostics:
            instruction, schema = classification_request(routes)
            encoded, usage = await self._structured(
                instruction,
                schema,
                "route_decision",
                evidence_json(text, self.language, context),
                diagnostics,
            )
            steps = route_decision(encoded, schema, text, routes, context)
            diagnostics["response"] = completion_diagnostic(
                "stop",
                usage,
                {"content": {"steps": [{"path": step.path} for step in steps]}},
            )
            return steps

    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Request one minimal correction and classify the repaired request together."""
        with provider_attempt(
            "kilo", "routing", self.model, operation="recover_transcript"
        ) as diagnostics:
            instruction, schema = recovery_request(routes)
            encoded, usage = await self._structured(
                instruction,
                schema,
                "transcript_recovery",
                evidence_json(text, self.language, context),
                diagnostics,
            )
            recovery = read_recovery(encoded, text, routes, context)
            diagnostics["response"] = completion_diagnostic(
                "stop",
                usage,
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
        """Require one native tool or clarification and validate its arguments."""
        with provider_attempt(
            "kilo", "routing", self.model, operation="select"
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
            # ERNIE can finish with plain text in auto mode. Other endpoints, including Kimi, use auto.
            payload["tool_choice"] = (
                "required" if self.model == DEFAULT_KILO_ROUTER_MODEL else "auto"
            )
            payload["parallel_tool_calls"] = False
            reply, usage = await self._complete(payload, "tool_calls", diagnostics)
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
            decision = tool_decision(ToolCall(name, arguments, identifier), tools)
            diagnostics["response"] = completion_diagnostic(
                "tool_calls",
                usage,
                {"tool_calls": [{"type": "function", "function": {"name": name}}]},
            )
            return decision

    async def aclose(self) -> None:
        """Release the intent router's dedicated connection pool."""
        await self.client.aclose()
