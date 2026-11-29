"""Isolated semantic classification followed by a branch-local native Gemini function call."""

import json
from collections.abc import Sequence

from jsonschema import Draft202012Validator

from xupon.adapters.intent_routing.gemini.client import VertexClient
from xupon.adapters.intent_routing.gemini.prompt import (
    CLASSIFY,
    SELECT,
    clarification_spec,
    classification_schema,
    declaration,
)
from xupon.conversation.routing.catalogue import ROUTE_DESCRIPTIONS, validate_call
from xupon.conversation.routing.contracts import (
    CONTROL_PATHS,
    Clarification,
    RouteContext,
    RouteStep,
    RoutingError,
    ToolSpec,
    validate_steps,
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
        self, instruction: str, text: str, context: RouteContext
    ) -> dict[str, object]:
        """Build a fresh routing request from the utterance and the supplied compact route context."""
        evidence: dict[str, object] = {
            "utterance": text,
            "speech_language": self.language,
        }
        if context:
            evidence["recent_records"] = list(context[-2:])
        return {
            "systemInstruction": {"parts": [{"text": instruction}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": json.dumps(evidence, ensure_ascii=False)}],
                }
            ],
            "generationConfig": {
                "candidateCount": 1,
                "maxOutputTokens": 4096,
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }

    @measure("gemini", "routing")
    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Validate the structured classification and return ordered steps within the offered paths."""
        allowed = tuple(dict.fromkeys((*routes, *CONTROL_PATHS)))
        descriptions = "\n".join(
            f"{path}: {ROUTE_DESCRIPTIONS.get(path, path)}" for path in allowed
        )
        payload = self._request(
            CLASSIFY + "\nEnabled paths:\n" + descriptions, text, context
        )
        schema = classification_schema(allowed)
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
        try:
            value: object = json.loads("".join(str(part["text"]) for part in parts))
        except ValueError as error:
            raise RoutingError("Invalid intent JSON") from error
        if not isinstance(value, dict) or not Draft202012Validator(schema).is_valid(
            value
        ):
            raise RoutingError("Invalid route decision structure")
        steps = [
            RouteStep(
                item["path"],
                item["text"],
                item.get("question", ""),
                tuple(item.get("entities", ())),
                item.get("resumes_pending", False),
            )
            for item in value["steps"]
        ]
        if any(
            step.resumes_pending
            and not any(
                record.get("outcome") == "pending"
                and record.get("path") in (step.path, "clarify")
                for record in context[-2:]
            )
            for step in steps
        ):
            raise RoutingError("No pending question matches the proposed continuation")
        return validate_steps(text, steps, routes)

    @measure("gemini", "routing")
    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Offer only tools in the chosen branch. Return a validated call or a question for missing information."""
        if not tools:
            raise RoutingError("There are no available tools in this branch")
        payload = self._request(
            SELECT + (("\n" + hints) if hints else ""), step.text, context
        )
        clarifiers = {clarification_spec(tool).name: tool for tool in tools}
        declarations = [
            declaration(spec)
            for tool in tools
            for spec in (tool, clarification_spec(tool))
        ]
        payload["tools"] = [{"functionDeclarations": declarations}]
        payload["toolConfig"] = {
            "functionCallingConfig": {
                "mode": "ANY",
                "allowedFunctionNames": [item["name"] for item in declarations],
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
        call = ToolCall(name, arguments, identifier)
        if name in clarifiers:
            tool = clarifiers[name]
            validate_call(call, (clarification_spec(tool),))
            question = arguments["question"].strip()
            if not question:
                raise RoutingError("The clarification is empty")
            return Clarification(
                question, tool.name, arguments.get("known_arguments", {})
            )
        return validate_call(call, tools)

    async def aclose(self) -> None:
        """Release the router's dedicated client."""
        await self.client.aclose()
