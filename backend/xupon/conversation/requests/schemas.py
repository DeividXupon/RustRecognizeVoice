"""Bound and validate structured output shared by the request model providers."""

from collections.abc import Sequence
from typing import Literal, cast

from jsonschema import Draft202012Validator

from xupon.conversation.requests.contracts import (
    Action,
    Decision,
    Evaluation,
    IntentKind,
    JsonObject,
    Policy,
    PolicyError,
    RequestError,
    StructuredIntent,
    object_value,
    strings,
)
from xupon.conversation.routing.contracts import ToolSpec


def _text(length: int = 1200, *, empty: bool = False) -> JsonObject:
    """Limit a text field in characters and reject empty required values locally."""
    return {"type": "string", "minLength": int(not empty), "maxLength": length}


def _array(item: JsonObject, limit: int = 16) -> JsonObject:
    """Cap collection sizes to keep voice-turn model payloads bounded."""
    return {"type": "array", "items": item, "maxItems": limit}


def _object(properties: dict[str, JsonObject], *optional: str) -> JsonObject:
    """Require every contract field except those explicitly declared optional."""
    return {
        "type": "object",
        "properties": properties,
        "required": [name for name in properties if name not in optional],
        "additionalProperties": False,
    }


def _enum(*values: str) -> JsonObject:
    """Declare an accepted set of model-produced labels."""
    return {"type": "string", "enum": list(values)}


_BOOL: JsonObject = {"type": "boolean"}
_JSON: JsonObject = {"type": "object", "maxProperties": 24}
_STRINGS = _array(_text())
_LEVEL = _enum("low", "medium", "high")
_INDEXES = _array({"type": "integer", "minimum": 0})
CONTEXT_TOPIC_CHARACTERS = 80

CONTEXT_SCHEMA = _object(
    {
        "resolved_message": _text(8000),
        "resolved_references": _array(
            _object(
                {
                    "reference": _text(200),
                    "value": _text(200),
                    "source": _enum(
                        "conversation_history", "session_summary", "pending_request"
                    ),
                    "source_id": _text(200),
                }
            )
        ),
        "relevant_context": _object(
            {
                "current_topic": {
                    "type": "string",
                    "description": (
                        f"Optional public topic from eligible evidence, up to {CONTEXT_TOPIC_CHARACTERS} characters."
                    ),
                },
                "history_ids": _array(_text(200), 25),
            },
            "current_topic",
        ),
        "unresolved_references": _STRINGS,
        "resumes_pending": _BOOL,
        "transcript_edits": _array(
            _object({"source": _text(48), "replacement": _text(48)}), 2
        ),
    },
    "transcript_edits",
)
INTENT_SCHEMA = _object(
    {
        "goal": _text(),
        "intent": _enum(
            "conversation", "explanation", "information_retrieval", "action", "mixed"
        ),
        "explicit_requirements": _STRINGS,
        "entities": {
            "type": "object",
            "maxProperties": 24,
            "additionalProperties": True,
        },
        "constraints": _STRINGS,
        "preferences": _STRINGS,
        "implicit_inferences": _STRINGS,
        "topic_note": _object({"subject": _text(80), "detail": _text(180, empty=True)}),
    },
    "topic_note",
)
EVALUATION_SCHEMA = _object(
    {
        "reason": _text(),
        "requirements_satisfied": _INDEXES,
        "unmet_requirements": _INDEXES,
        "candidate_supported": _BOOL,
        "goal_satisfied": _BOOL,
        "can_replan": _BOOL,
        "decision": _enum("replan", "finalize"),
        "feedback": _text(empty=True),
    },
    "candidate_supported",
)


def _tool_action(tool: JsonObject, arguments: JsonObject) -> JsonObject:
    """Describe a tool proposal and its quote from the current request."""
    return _object({"tool": tool, "arguments": arguments, "source_quote": _text(8000)})


_TOOL_ACTION = _tool_action(_text(100), _JSON)
_ACTIONS: dict[Decision, JsonObject] = {
    "execute_tool": _TOOL_ACTION,
    "confirm": _TOOL_ACTION,
    "respond": _object({"focus": _text(empty=True)}),
    "clarify": _object({"question": _text()}),
}


def policy_schema(tools: Sequence[ToolSpec]) -> JsonObject:
    """Expose required fields for each step and reuse enabled tool input schemas."""
    step: dict[str, JsonObject] = {
        "decision": _enum(*_ACTIONS) if tools else _enum("respond", "clarify"),
        "action": {
            "anyOf": [
                _ACTIONS["respond"],
                _ACTIONS["clarify"],
                *(_tool_action(_enum(tool.name), tool.input_schema) for tool in tools),
            ]
        },
    }
    return _object(
        {
            **step,
            "ambiguity": _object(
                {"blocking": _BOOL, "missing_required_information": _STRINGS}
            ),
            "assumptions": _STRINGS,
            "risk": _object({"action_risk": _LEVEL, "wrong_assumption_cost": _LEVEL}),
            "reason": _text(),
            "remaining_actions": _array(_object(step), 15),
        },
        "remaining_actions",
    )


def checked(
    value: object, schema: JsonObject, error: type[RequestError] = RequestError
) -> JsonObject:
    """Apply the same validation to hosted, fixture and restored model output."""
    if not Draft202012Validator(schema).is_valid(value):
        raise error("Invalid structured request output")
    return object_value(value)


def parse_policy(value: JsonObject, schema: JsonObject) -> Policy:
    """Validate the decision-specific action contracts and the ordered suffix."""
    root = checked(value, schema, PolicyError)
    steps = [root, *cast(list[JsonObject], root.get("remaining_actions", []))]
    actions = []
    for step in steps:
        decision = cast(Decision, step["decision"])
        action = checked(step["action"], _ACTIONS[decision], PolicyError)
        if any(
            isinstance(item, str) and not item.strip()
            for key, item in action.items()
            if key != "focus"
        ):
            raise PolicyError("Empty decision argument")
        actions.append(Action(decision, action))
    if any(step.decision == "respond" for step in actions[:-1]):
        raise PolicyError("A response can only conclude the plan")
    if sum(step.decision == "clarify" for step in actions) > 1:
        raise PolicyError("A plan can ask one clarification at a time")
    ambiguity = object_value(root["ambiguity"])
    if ambiguity["blocking"] and not any(
        step.decision == "clarify" for step in actions
    ):
        raise PolicyError("A blocked plan needs a clarification")
    return Policy(
        tuple(actions),
        ambiguity,
        strings(root["assumptions"]),
        object_value(root["risk"]),
        cast(str, root["reason"]),
    )


def parse_intent(request: str, value: JsonObject) -> StructuredIntent:
    """Construct an objective from its validated model or journal projection."""
    fields = checked(value, INTENT_SCHEMA)
    note = fields.get("topic_note")
    if (
        isinstance(note, dict)
        and cast(str, note["subject"]).casefold() not in request.casefold()
    ):
        note = None
    return StructuredIntent(
        request,
        cast(str, fields["goal"]),
        cast(IntentKind, fields["intent"]),
        strings(fields["explicit_requirements"]),
        object_value(fields["entities"]),
        strings(fields["constraints"]),
        strings(fields["preferences"]),
        strings(fields["implicit_inferences"]),
        object_value(note) if note is not None else None,
    )


def parse_evaluation(value: JsonObject, requirement_count: int) -> Evaluation:
    """Require a complete, disjoint partition of the requested requirements."""
    data = checked(value, EVALUATION_SCHEMA)
    met = tuple(cast(list[int], data["requirements_satisfied"]))
    unmet = tuple(cast(list[int], data["unmet_requirements"]))
    if sorted((*met, *unmet)) != list(range(requirement_count)):
        raise RequestError("Evaluation references unknown or duplicate requirements")
    satisfied = cast(bool, data["goal_satisfied"])
    can_replan = cast(bool, data["can_replan"])
    supported = cast(bool, data.get("candidate_supported", satisfied))
    if (
        satisfied
        and (unmet or can_replan or not supported)
        or (data["decision"] == "replan") != can_replan
    ):
        raise RequestError("Inconsistent evaluation")
    return Evaluation(
        satisfied,
        met,
        unmet,
        cast(str, data["reason"]),
        can_replan,
        cast(Literal["replan", "finalize"], data["decision"]),
        cast(str, data["feedback"]),
        supported,
    )
