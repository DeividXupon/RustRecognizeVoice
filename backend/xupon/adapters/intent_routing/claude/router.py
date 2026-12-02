"""Translate Claude tool-use blocks into locally validated routing decisions."""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager

import httpx

from xupon.adapters.auth.claude import invalid, messages, record, usage_counts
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
        """Use a synthetic result function to deliver a schema-valid Messages object."""
        evidence = structured_input(operation, payload)
        spec = ToolSpec(
            operation, "Report the structured result of this operation.", schema
        )
        async with self._call(
            operation, evidence, system, [spec], structured=True
        ) as call:
            return structured_result(call.arguments, schema)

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
