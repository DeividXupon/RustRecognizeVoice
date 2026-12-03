"""Typed values and state transitions for objective-oriented requests."""

from dataclasses import asdict, dataclass, field
from typing import Literal, TypeAlias, cast

from xupon.conversation.ports import AnswerError, InputSource

JsonObject: TypeAlias = dict[str, object]
Status: TypeAlias = Literal[
    "received",
    "contextualizing",
    "understanding",
    "deciding",
    "executing",
    "evaluating",
    "replanning",
    "awaiting_user",
    "completed",
    "partially_completed",
    "failed",
    "cancelled",
]
Decision: TypeAlias = Literal["execute_tool", "respond", "clarify", "confirm"]
IntentKind: TypeAlias = Literal[
    "conversation", "explanation", "information_retrieval", "action", "mixed"
]
ReferenceSource: TypeAlias = Literal[
    "conversation_history", "session_summary", "pending_request"
]
TERMINAL = frozenset({"completed", "partially_completed", "failed", "cancelled"})
TRANSITIONS: dict[Status, frozenset[Status]] = {
    "received": frozenset({"contextualizing", "executing"}),
    "contextualizing": frozenset({"understanding"}),
    "understanding": frozenset({"deciding"}),
    "deciding": frozenset({"executing", "awaiting_user", "evaluating"}),
    "executing": frozenset({"contextualizing", "evaluating", "awaiting_user"}),
    "evaluating": frozenset({"completed", "partially_completed", "replanning"}),
    "replanning": frozenset({"deciding", "evaluating"}),
    "awaiting_user": frozenset({"contextualizing", "executing"}),
    "completed": frozenset(),
    "partially_completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}


class RequestError(AnswerError):
    """Reject an invalid request stage, proposal or state transition."""


class PolicyError(RequestError):
    """Reject a malformed proposal before any of its actions can run."""


@dataclass(frozen=True, slots=True)
class Input:
    """Keep the final source text and its normalized counterpart for one utterance."""

    message: str
    normalized: str
    source: InputSource = "stt"


@dataclass(frozen=True, slots=True)
class Reference:
    """Describe a replacement grounded in an eligible excerpt or summary."""

    reference: str
    value: str
    source: ReferenceSource
    source_id: str


@dataclass(frozen=True, slots=True)
class ContextResolution:
    """Keep contextual wording and provenance separate from the immutable input."""

    original_message: str
    resolved_message: str
    resolved_references: tuple[Reference, ...] = ()
    current_topic: str = ""
    history_ids: tuple[str, ...] = ()
    unresolved_references: tuple[str, ...] = ()
    resumes_pending: bool = False
    transcript_edits: tuple[JsonObject, ...] = ()
    validation_error: str = ""

    def json(self) -> JsonObject:
        """Represent the resolver contract in the journal and later stages."""
        return {
            "original_message": self.original_message,
            "resolved_message": self.resolved_message,
            "resolved_references": [asdict(item) for item in self.resolved_references],
            "relevant_context": {
                "current_topic": self.current_topic,
                "history_ids": list(self.history_ids),
            },
            "unresolved_references": list(self.unresolved_references),
            "resumes_pending": self.resumes_pending,
            "transcript_edits": list(self.transcript_edits),
            "validation_error": self.validation_error,
        }


@dataclass(frozen=True, slots=True)
class StructuredIntent:
    """Describe the requested outcome and its constraints independently of execution."""

    request: str
    goal: str
    intent: IntentKind
    explicit_requirements: tuple[str, ...]
    entities: JsonObject
    constraints: tuple[str, ...]
    preferences: tuple[str, ...]
    implicit_inferences: tuple[str, ...]
    topic_note: JsonObject | None = None

    def json(self) -> JsonObject:
        """Represent the objective in the policy and evaluation contracts."""
        return {
            key: value for key, value in asdict(self).items() if key != "topic_note"
        }


@dataclass(frozen=True, slots=True)
class Action:
    """Represent the discriminator and corresponding validated policy payload."""

    decision: Decision
    action: JsonObject


@dataclass(frozen=True, slots=True)
class Policy:
    """Record one strategy, possibly with several ordered actions."""

    steps: tuple[Action, ...]
    ambiguity: JsonObject
    assumptions: tuple[str, ...]
    risk: JsonObject
    reason: str

    def json(self) -> JsonObject:
        """Expose the first decision and the authorized plan suffix in wire order."""
        return {
            **asdict(self.steps[0]),
            "ambiguity": self.ambiguity,
            "assumptions": list(self.assumptions),
            "risk": self.risk,
            "reason": self.reason,
            "remaining_actions": [asdict(step) for step in self.steps[1:]],
        }


@dataclass(frozen=True, slots=True)
class Evaluation:
    """Describe whether the current evidence fulfills the objective."""

    goal_satisfied: bool
    requirements_satisfied: tuple[int, ...]
    unmet_requirements: tuple[int, ...]
    reason: str
    can_replan: bool
    decision: Literal["replan", "finalize"]
    feedback: str
    candidate_supported: bool = False

    def json(self) -> JsonObject:
        """Return a serializable assessment for the journal and policy."""
        return asdict(self)


@dataclass(slots=True)
class Iteration:
    """Retain one strategy's accumulated outputs and any candidate assessment."""

    number: int
    policy: Policy
    results: list[JsonObject] = field(default_factory=list)
    evaluation: Evaluation | None = None


@dataclass(slots=True)
class RequestContext:
    """Track a logical request across voice turns without interpreting its contents."""

    request_id: str
    inputs: list[Input]
    max_replans: int
    status: Status = "received"
    resolutions: list[ContextResolution] = field(default_factory=list)
    intents: list[StructuredIntent] = field(default_factory=list)
    iterations: list[Iteration] = field(default_factory=list)
    earlier_attempts: list[JsonObject] = field(default_factory=list)
    replan_count: int = 0
    result: JsonObject | None = None
    history: list[JsonObject] = field(default_factory=list)

    def transition(self, status: Status) -> None:
        """Permit only the declared lifecycle transitions and terminal interruptions."""
        if self.status in TERMINAL or (
            status not in TRANSITIONS[self.status]
            and status not in {"failed", "cancelled"}
        ):
            raise RequestError(
                f"Invalid request transition from {self.status} to {status}"
            )
        self.status = status

    def attempts(self) -> list[JsonObject]:
        """Provide prior evidence to replanning in attempt order."""
        previous = self.earlier_attempts.copy()
        for item in self.iterations:
            previous.append(
                {
                    "number": item.number,
                    "policy": item.policy.json(),
                    "results": item.results.copy(),
                    "evaluation": item.evaluation.json() if item.evaluation else None,
                }
            )
        return previous


def object_value(value: object) -> JsonObject:
    """Convert a schema-checked JSON object into the domain type."""
    if not isinstance(value, dict):
        raise RequestError("Expected a structured object")
    return cast(JsonObject, value)


def strings(value: object) -> tuple[str, ...]:
    """Read a schema-checked JSON string list as immutable values."""
    return tuple(cast(list[str], value))
