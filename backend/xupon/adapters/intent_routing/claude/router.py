"""Translate Claude Messages JSON and tool-use blocks into validated decisions."""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager

import httpx

from xupon.adapters.auth.claude import invalid, messages, record, usage_counts
from xupon.adapters.intent_routing._structured_outputs.policy_schema import (
    ENCODED_ARGUMENTS_INSTRUCTION,
    decode_policy,
    policy_response_schema,
)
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
    validate_route_decision,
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
from xupon.storage.spans import provider_attempt


def _output_schema(value: object) -> object:
    """Drop limits unsupported by Messages JSON output from the compact policy schema."""
    if isinstance(value, dict):
        return {
            key: _output_schema(child)
            for key, child in value.items()
            if key not in {"minLength", "maxLength", "maxItems"}
        }
    if isinstance(value, list):
        return [_output_schema(child) for child in value]
    return value


class ClaudeIntentRouter:
    """Use a fresh Messages request for each classification, repair and branch selection."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Bind a model and the language of any clarification question."""
        self.model = model
        self.language = language
        self._client = httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(25, connect=5)
        )

    @asynccontextmanager
    async def _call(
        self,
        operation: str,
        evidence: str,
        instruction: str,
        specs: Sequence[ToolSpec],
        *,
        structured: bool = False,
    ) -> AsyncIterator[ToolCall]:
        """Offer only the supplied tools and attach provider evidence to rejected calls."""
        usage = ModelUsage()
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": 4096,
            "system": instruction
            + "\nReturn the result by calling exactly one supplied tool.",
            "messages": [{"role": "user", "content": evidence}],
            "tools": [
                {
                    "name": s.name,
                    "description": s.description,
                    "input_schema": s.input_schema,
                }
                for s in specs
            ],
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
        }
        with provider_attempt(
            "claude",
            "routing",
            self.model,
            owner=usage,
            operation=operation,
            include_failed_usage=structured,
        ) as diagnostic:
            async with messages(
                self._client, payload, RouterUnavailable, 30
            ) as response:
                raw = await response.aread()
                data = record(response, raw, RouterUnavailable)
                usage.last_usage = usage_counts(data.get("usage"))
                # A schema rejection can echo conversation data in the model output.
                validation_body = b"" if structured else raw
                blocks = data.get("content")
                calls = (
                    [
                        block
                        for block in blocks
                        if isinstance(block, dict) and block.get("type") == "tool_use"
                    ]
                    if isinstance(blocks, list)
                    else []
                )
                if data.get("stop_reason") != "tool_use" or len(calls) != 1:
                    invalid(
                        response, validation_body, RoutingError, "expected_one_tool"
                    )
                call = calls[0]
                if (
                    not isinstance(name := call.get("name"), str)
                    or not isinstance(identifier := call.get("id"), str)
                    or not identifier
                    or not isinstance(args := call.get("input"), dict)
                    or name not in {s.name for s in specs}
                ):
                    invalid(response, validation_body, RoutingError, "invalid_tool")
                diagnostic["response"] = {
                    "http_status": response.status_code,
                    "body": {"tool": name},
                }
                try:
                    yield ToolCall(name, args, identifier)
                except RoutingError:
                    invalid(response, validation_body, RoutingError, "invalid_decision")

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Read a validated policy or a structured result from the requested stage."""
        evidence = structured_input(operation, payload)
        if operation == "decide_policy":
            return await self._policy(system, evidence, schema)
        spec = ToolSpec(
            operation, "Report the structured result of this operation.", schema
        )
        async with self._call(
            operation, evidence, system, [spec], structured=True
        ) as call:
            return structured_result(call.arguments, schema)

    async def _policy(
        self, instruction: str, evidence: str, schema: dict[str, object]
    ) -> dict[str, object]:
        """Decode a compact JSON plan and enforce the full local policy schema."""
        compact = policy_response_schema(schema)
        if compact is not schema:
            instruction += ENCODED_ARGUMENTS_INSTRUCTION
        payload = {
            "model": self.model,
            "max_tokens": 4096,
            "system": instruction,
            "messages": [{"role": "user", "content": evidence}],
            "output_config": {
                "format": {"type": "json_schema", "schema": _output_schema(compact)}
            },
        }
        usage = ModelUsage()
        with provider_attempt(
            "claude",
            "routing",
            self.model,
            owner=usage,
            operation="decide_policy",
            include_failed_usage=True,
        ) as diagnostic:
            async with messages(
                self._client, payload, RouterUnavailable, 30
            ) as response:
                data = record(response, await response.aread(), RouterUnavailable)
                usage.last_usage = usage_counts(data.get("usage"))
                reason = data.get("stop_reason")
                # A rejected HTTP 200 message may contain private conversation data.
                if reason != "end_turn":
                    code = (
                        reason
                        if reason in ("max_tokens", "refusal")
                        else "incomplete_policy"
                    )
                    invalid(response, b"", RoutingError, str(code))
                blocks = data.get("content")
                if not isinstance(blocks, list) or any(
                    not isinstance(block, dict)
                    or block.get("type")
                    not in ("text", "thinking", "redacted_thinking")
                    for block in blocks
                ):
                    invalid(response, b"", RoutingError, "expected_policy_json")
                output = [
                    block.get("text") for block in blocks if block.get("type") == "text"
                ]
                if len(output) != 1 or not isinstance(encoded := output[0], str):
                    invalid(response, b"", RoutingError, "expected_policy_json")
                try:
                    result = structured_result(decode_policy(encoded), schema)
                except RoutingError:
                    invalid(response, b"", RoutingError, "invalid_decision")
                diagnostic["response"] = {"http_status": response.status_code}
                return result

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Validate the model's reported paths against the current utterance."""
        instruction, schema = classification_request(routes)
        spec = ToolSpec(
            "route_decision", "Report the classification of this utterance.", schema
        )
        async with self._call(
            "classify", evidence_json(text, self.language, context), instruction, [spec]
        ) as call:
            return validate_route_decision(
                call.arguments, schema, text, routes, context
            )

    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Validate one proposed transcript correction and the associated new routes."""
        instruction, schema = recovery_request(routes)
        spec = ToolSpec(
            "transcript_recovery",
            "Report whether a minimal transcript correction is justified.",
            schema,
        )
        async with self._call(
            "recover_transcript",
            evidence_json(text, self.language, context),
            instruction,
            [spec],
        ) as call:
            return read_recovery(json.dumps(call.arguments), text, routes, context)

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Return one validated branch-local call or clarification for Xupon to handle."""
        instruction, specs = selection_request(tools, hints)
        async with self._call(
            "select", evidence_json(step, self.language, context), instruction, specs
        ) as call:
            return tool_decision(call, tools)

    async def aclose(self) -> None:
        """Release the reusable HTTP client."""
        await self._client.aclose()
