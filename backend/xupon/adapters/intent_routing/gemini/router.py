"""Isolated semantic classification followed by a branch-local native Gemini function call."""

from collections.abc import Mapping, Sequence

from xupon.adapters.intent_routing._structured_outputs.policy_schema import (
    ENCODED_ARGUMENTS_INSTRUCTION,
    decode_policy,
    policy_response_schema,
)
from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.conversation.routing.contracts import (
    Clarification,
    RouteContext,
    RouteStep,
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
from xupon.storage.spans import measure, provider_attempt


class GeminiIntentRouter:
    """Select intent paths and typed tool arguments separately from conversational writing."""

    def __init__(self, client: VertexClient, language: str) -> None:
        """Bind a dedicated model client and language for clarification prompts."""
        self.client = client
        self.language = language

    def _request(self, instruction: str, evidence: str) -> dict[str, object]:
        """Keep the instruction in a separate field from operation evidence."""
        return {
            "systemInstruction": {"parts": [{"text": instruction}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": evidence}],
                }
            ],
            "generationConfig": {
                "candidateCount": 1,
                "maxOutputTokens": 4096,
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }

    async def _structured(
        self,
        instruction: str,
        schema: dict[str, object],
        evidence: str,
        usage: dict[str, int] | None = None,
    ) -> str:
        """Return the structured response text and reject unexpected tool calls."""
        payload = self._request(instruction, evidence)
        payload["generationConfig"] = {
            "candidateCount": 1,
            "maxOutputTokens": 4096,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
        }
        parts = await self.client.parts(payload, usage)
        if not parts or any(
            "functionCall" in part or not isinstance(part.get("text"), str)
            for part in parts
        ):
            raise RoutingError("Expected a structured route decision")
        return "".join(str(part["text"]) for part in parts)

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Run one schema-constrained operation on the configured Vertex model."""
        evidence = structured_input(operation, payload)
        usage = ModelUsage()
        with provider_attempt(
            "gemini",
            "routing",
            self.client.model,
            owner=usage,
            operation=operation,
            include_failed_usage=True,
        ) as diagnostics:
            wire_schema = (
                policy_response_schema(schema)
                if operation == "decide_policy"
                else schema
            )
            projected = wire_schema is not schema
            if projected:
                system += ENCODED_ARGUMENTS_INSTRUCTION
            encoded = await self._structured(
                system, wire_schema, evidence, usage.last_usage
            )
            diagnostics["response"] = {"http_status": 200}
            return structured_result(
                decode_policy(encoded) if projected else encoded, schema
            )

    @measure("gemini", "routing")
    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Validate the structured classification and return ordered steps within the offered paths."""
        instruction, schema = classification_request(routes)
        encoded = await self._structured(
            instruction, schema, evidence_json(text, self.language, context)
        )
        return route_decision(encoded, schema, text, routes, context)

    @measure("gemini", "routing")
    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Request one minimal correction and classify the repaired request together."""
        instruction, schema = recovery_request(routes)
        encoded = await self._structured(
            instruction, schema, evidence_json(text, self.language, context)
        )
        return read_recovery(encoded, text, routes, context)

    @measure("gemini", "routing")
    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Offer only tools in the chosen branch. Return a validated call or a question for missing information."""
        instruction, specs = selection_request(tools, hints)
        payload = self._request(
            instruction, evidence_json(step, self.language, context)
        )
        declarations = [
            {
                "name": spec.name,
                "description": spec.description,
                "parametersJsonSchema": spec.input_schema,
            }
            for spec in specs
        ]
        payload["tools"] = [{"functionDeclarations": declarations}]
        payload["toolConfig"] = {
            "functionCallingConfig": {
                "mode": "ANY",
                "allowedFunctionNames": [spec.name for spec in specs],
            }
        }
        parts = await self.client.parts(payload)
        if len(parts) != 1 or not isinstance(raw := parts[0].get("functionCall"), dict):
            raise RoutingError("The router must select exactly one leaf function")
        name, arguments, identifier = (
            raw.get("name"),
            raw.get("args", {}),
            raw.get("id"),
        )
        if (
            not isinstance(name, str)
            or not isinstance(arguments, dict)
            or (identifier is not None and not isinstance(identifier, str))
        ):
            raise RoutingError("Malformed tool call")
        return tool_decision(ToolCall(name, arguments, identifier), tools)

    async def aclose(self) -> None:
        """Release the router's dedicated client."""
        await self.client.aclose()
