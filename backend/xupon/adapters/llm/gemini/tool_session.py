"""Translate Gemini tool messages and retain opaque thought signatures for the reply."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from typing import NotRequired, Protocol, TypedDict

from xupon.conversation.ports import AnswerError
from xupon.conversation.tools import ToolCall, ToolDecision
from xupon.storage.spans import measure


class Instruction(TypedDict):
    """A text part in the provider's system instruction."""

    parts: list[dict[str, str]]


class GeminiPayload(TypedDict):
    """Fields used to send a Gemini request with role-tagged content and optional tools."""

    systemInstruction: Instruction
    contents: list[dict[str, object]]
    generationConfig: dict[str, object]
    tools: NotRequired[list[dict[str, object]]]
    toolConfig: NotRequired[dict[str, object]]


class GeminiClient(Protocol):
    """Provider-side contract for consuming streamed candidate parts."""

    last_finish_reason: str

    def _parts(self, payload: GeminiPayload) -> AsyncGenerator[dict[str, object], None]:
        """Yield structured candidate parts for one request."""
        ...


def parse_call(value: object) -> ToolCall:
    """Extract a function call and require a name and an argument object before dispatch."""
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("name"), str)
        or not isinstance(value.get("args"), dict)
    ):
        raise AnswerError("Invalid model tool call")
    identifier = value.get("id")
    if identifier is not None and not isinstance(identifier, str):
        raise AnswerError("Invalid model tool call ID")
    return ToolCall(value["name"], value["args"], identifier)


class GeminiToolSession:
    """Keep a tool decision and its function response within one provider exchange."""

    def __init__(self, client: GeminiClient, payload: GeminiPayload) -> None:
        """Bind the writer transport and retain the request that produced the decision."""
        self.client = client
        self.payload = payload
        self.parts: list[dict[str, object]] = []

    @property
    def complete(self) -> bool:
        """Indicate whether the provider supplied a terminal decision."""
        return self.client.last_finish_reason == "STOP"

    def _request(
        self,
        instructions: Sequence[str],
        declarations: Sequence[dict[str, object]],
        allowed: list[str] | None = None,
    ) -> GeminiPayload:
        """Attach available declarations, steering instructions and optional allowed function names."""
        config: dict[str, object] = {"mode": "ANY"}
        if allowed:
            config["allowedFunctionNames"] = allowed
        return {
            **self.payload,
            "systemInstruction": {
                "parts": [
                    *self.payload["systemInstruction"]["parts"],
                    *({"text": text} for text in instructions),
                ]
            },
            "tools": [{"functionDeclarations": list(declarations)}],
            "toolConfig": {"functionCallingConfig": config},
        }

    @measure("gemini", "tool_selection")
    async def decide(
        self,
        instructions: Sequence[str],
        declarations: Sequence[dict[str, object]],
        token_limit: int | None,
    ) -> ToolDecision:
        """Gather function calls and visible text while tracking completion for the decision step."""
        request = self._request(instructions, declarations)
        if token_limit:
            request["generationConfig"] = dict(
                request["generationConfig"], maxOutputTokens=token_limit
            )
        async with aclosing(self.client._parts(request)) as stream:
            self.parts = [part async for part in stream]
        calls = tuple(
            parse_call(p["functionCall"]) for p in self.parts if "functionCall" in p
        )
        text = tuple(
            fragment
            for part in self.parts
            if isinstance(fragment := part.get("text"), str)
            and fragment
            and not part.get("thought")
        )
        return ToolDecision(calls, text, self.complete)

    async def finish(
        self,
        call: ToolCall,
        result: dict[str, object],
        instruction: str,
        reply_schema: dict[str, object],
    ) -> AsyncGenerator[ToolCall | str, None]:
        """Attach the verified tool result and stream the model's final reply or follow-up call."""
        response: dict[str, object] = {"name": call.name, "response": result}
        if call.identifier is not None:
            response["id"] = call.identifier
        request = self._request(
            [instruction], [reply_schema], [str(reply_schema["name"])]
        )
        request["contents"] = [
            *self.payload["contents"],
            {"role": "model", "parts": self.parts},
            {"role": "user", "parts": [{"functionResponse": response}]},
        ]
        async with aclosing(self.client._parts(request)) as stream:
            async for part in stream:
                if "functionCall" in part:
                    yield parse_call(part["functionCall"])
                elif (
                    isinstance(text := part.get("text"), str)
                    and text
                    and not part.get("thought")
                ):
                    yield text
