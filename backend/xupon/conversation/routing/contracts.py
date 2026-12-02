"""Contracts for interpreting one utterance without access to conversation transcripts or tools."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import NotRequired, Protocol, TypeAlias, TypedDict

from xupon.conversation.ports import AnswerError
from xupon.conversation.tools import ToolCall

RouteContext: TypeAlias = Sequence[Mapping[str, object]]
RECENT_RECORD_LIMIT = 4
SUMMARY_FIELD = "session_summary"
CONTROL_PATHS = (
    "conversation.answer",
    "conversation.reset",
    "needs_context",
    "clarify",
    "unavailable",
)


class MCPToolDescriptor(TypedDict):
    """Catalogue entry serialized by an MCP server using the protocol's wire field names."""

    name: str
    description: str
    inputSchema: dict[str, object]
    outputSchema: NotRequired[dict[str, object]]


class RoutingError(AnswerError):
    """The backend could not establish a complete, permitted routing decision."""


class RouterUnavailable(RoutingError):
    """A service or credential failure that can be reported to the user without exposing a request."""


@dataclass(frozen=True, slots=True)
class TopicNote:
    """Capture one reusable detail about a conversation topic."""

    subject: str
    detail: str


@dataclass(frozen=True, slots=True)
class RouteStep:
    """One ordered intent with its source utterance, optional clarification and extracted entities."""

    path: str
    text: str
    question: str = ""
    entities: tuple[str, ...] = ()
    resumes_pending: bool = False
    topic: TopicNote | None = None


@dataclass(frozen=True, slots=True)
class Clarification:
    """A question and already known arguments retained while waiting for the missing slot."""

    question: str
    tool_name: str = ""
    known_arguments: dict[str, object] = field(default_factory=dict)
    search_options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A named tool with explicit input and optional output schemas."""

    name: str
    description: str
    input_schema: dict[str, object]
    output_schema: dict[str, object] | None = None

    def as_mcp(self) -> MCPToolDescriptor:
        """Export the catalogue entry for an MCP tools/list response.

        Returns:
            The wire descriptor with inputSchema and, when supplied, outputSchema.

        Raises:
            ValueError: An input or output schema has a non-object root.

        Example:
            >>> spec = ToolSpec("list_rooms", "List configured rooms.", {"type": "object"})
            >>> spec.as_mcp()["inputSchema"]
            {'type': 'object'}
        """
        if self.input_schema.get("type") != "object" or (
            self.output_schema is not None
            and self.output_schema.get("type") != "object"
        ):
            raise ValueError(
                "MCP tool input and output schemas must describe an object at the root"
            )
        descriptor: MCPToolDescriptor = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
        if self.output_schema is not None:
            descriptor["outputSchema"] = self.output_schema
        return descriptor


class IntentRouter(Protocol):
    """Classify and select tools independently of the writer's conversation history."""

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Return ordered route steps from the available paths and compact routing context."""
        ...

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Return a tool call or clarification within the chosen branch."""
        ...

    async def aclose(self) -> None:
        """Release the dedicated intent model's resources."""
        ...


class StructuredModel(Protocol):
    """Translate a stage-specific prompt and bounded evidence into a validated JSON object."""

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: dict[str, object],
    ) -> dict[str, object]:
        """Return one schema-valid result without invoking an external tool."""
        ...

    async def aclose(self) -> None:
        """Release the structured model's transport resources."""
        ...


class ConfiguredIntentModel(IntentRouter, StructuredModel, Protocol):
    """Provider configured for structured interpretation and existing routing callers."""


def validate_steps(
    text: str, steps: Sequence[RouteStep], routes: Sequence[str]
) -> tuple[RouteStep, ...]:
    """Require ordered, disjoint quotes and retain negation and other qualifiers in their original step."""
    if (
        not steps
        or any(step.path == "needs_context" for step in steps)
        and len(steps) != 1
    ):
        raise RoutingError("Incomplete intent decision")
    allowed = set(routes).union(CONTROL_PATHS)
    cursor = 0
    for index, step in enumerate(steps):
        if step.path not in allowed or not step.text.strip():
            raise RoutingError("Unknown route or missing source text")
        if (step.path == "clarify") != bool(step.question.strip()):
            raise RoutingError("Invalid clarification")
        if (
            len(step.entities) > 5
            or len(set(step.entities)) != len(step.entities)
            or any(
                not entity.strip() or len(entity) > 80 or entity not in step.text
                for entity in step.entities
            )
        ):
            raise RoutingError(
                "Routing entities must quote distinct subjects from the request"
            )
        start = text.find(step.text, cursor)
        if start < 0:
            raise RoutingError("Intent segments must quote the utterance in order")
        # A model may put the conjunction between two quoted requests. Any other words
        # must be assigned to a step, particularly “don't”, “how” and their equivalents.
        gap = text[cursor:start].strip(" \n\r\t,.;:!?–—")
        if gap and (
            index == 0
            or gap.casefold()
            not in {"and", "then", "and then", "e", "depois", "e depois"}
        ):
            raise RoutingError("Routing dropped part of the utterance")
        cursor = start + len(step.text)
    if text[cursor:].strip(" \n\r\t,.;:!?–—"):
        raise RoutingError("Routing dropped the end of the utterance")
    return tuple(steps)
