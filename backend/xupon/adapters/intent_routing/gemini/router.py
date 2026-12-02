"""Isolated semantic classification followed by a branch-local native Gemini function call."""

from collections.abc import Sequence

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
from xupon.conversation.tools import ToolCall
from xupon.storage.spans import measure


class GeminiIntentRouter:
    """Select intent paths and typed tool arguments separately from conversational writing."""

    def __init__(self, client: VertexClient, language: str) -> None:
        """Bind a dedicated model client and language for clarification prompts."""
        self.client = client
        self.language = language

    def _request(
        self, instruction: str, text: str | RouteStep, context: RouteContext
    ) -> dict[str, object]:
        """Build a fresh routing request from the utterance and the supplied compact route context."""
        return {
            "systemInstruction": {"parts": [{"text": instruction}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": evidence_json(text, self.language, context)}],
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
        text: str,
        context: RouteContext,
    ) -> str:
        """Return the structured response text and reject unexpected tool calls."""
        payload = self._request(instruction, text, context)
        payload["generationConfig"] = {
            "candidateCount": 1,
            "maxOutputTokens": 4096,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
        }
        parts = await self.client.parts(payload)
        if not parts or any(
            "functionCall" in part or not isinstance(part.get("text"), str)
            for part in parts
        ):
            raise RoutingError("Expected a structured route decision")
        return "".join(str(part["text"]) for part in parts)

    @measure("gemini", "routing")
    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Validate the structured classification and return ordered steps within the offered paths."""
        instruction, schema = classification_request(routes)
        encoded = await self._structured(instruction, schema, text, context)
        return route_decision(encoded, schema, text, routes, context)

    @measure("gemini", "routing")
    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Request one minimal correction and classify the repaired request together."""
        instruction, schema = recovery_request(routes)
        encoded = await self._structured(instruction, schema, text, context)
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
        payload = self._request(instruction, step, context)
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
