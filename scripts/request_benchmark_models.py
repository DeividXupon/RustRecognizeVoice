"""Deterministic model and tool fixtures for a paired request behavior benchmark."""

import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from typing import cast

from request_evaluation import Scenario, contains
from routing_evaluation import Call
from xupon.conversation.ports import HistoryItem
from xupon.conversation.routing.contracts import (
    Clarification,
    RouteContext,
    RouteStep,
    ToolSpec,
)
from xupon.conversation.routing.steps import LocalTool
from xupon.conversation.tools import ToolCall
from xupon.features.research.errors import ResearchNoEvidence

JsonObject = dict[str, object]
LIGHT = "set_workshop_light"
LIGHT_PATH = "tools.workshop"


class SimulatedTools:
    """Publish comparable public fixture evidence without contacting a real service."""

    def __init__(self) -> None:
        """Begin with an empty per-turn call ledger."""
        self.calls: list[Call] = []
        self.case: Scenario | None = None

    def turn(self, case: Scenario) -> None:
        """Apply this turn's scripted tool conditions to either architecture."""
        self.case = case
        self.calls.clear()

    async def forecast(self, args: JsonObject) -> JsonObject:
        """Return a dated forecast recorded by the normal invocation path."""
        self.calls.append(Call.capture("consultar_clima", args))
        return {"location": args.get("local"), "temperature_c": 20, "summary": "Clear"}

    async def search(
        self, query: str, *, conversation_id: str | None = None
    ) -> JsonObject:
        """Return fixture evidence after the initial empty search in a retry scenario."""
        call = Call.capture("consultar_web", {"consulta": query})
        repeated = call in self.calls
        self.calls.append(call)
        case = self.case
        assert case is not None
        if case.replans and (len(self.calls) == 1 or repeated):
            raise ResearchNoEvidence("The synthetic index returned no entries.")
        return {
            "text": case.sample.reply,
            "sources": [
                {"title": "Reference catalog", "url": "https://example.org/catalog"}
            ],
        }

    async def aclose(self) -> None:
        """Close the synthetic research engine."""

    def close(self) -> None:
        """Meet the fixture's synchronous service lifecycle."""

    def extension(self) -> LocalTool:
        """Offer a mock mutation that requires the candidate's default confirmation."""

        async def set_light(args: JsonObject) -> JsonObject:
            """Capture the proposed change without operating a device."""
            self.calls.append(Call.capture(LIGHT, args))
            return {"status": "success", "state": args["state"]}

        return LocalTool(
            ToolSpec(
                LIGHT,
                "Set the workshop light.",
                {
                    "type": "object",
                    "properties": {"state": {"enum": ["on", "off"]}},
                    "required": ["state"],
                    "additionalProperties": False,
                },
            ),
            set_light,
        )


def arguments(case: Scenario, *, alternative: bool = False) -> JsonObject:
    """Construct a fixture query or weather forecast from the referenced entity."""
    if case.tool == "consultar_clima":
        return {"local": "Paris", "pais": "FR", "dias_a_frente": 0}
    suffix = " publisher entries" if alternative else " entries"
    return {"consulta": case.sample.subject + (suffix if case.replans else "")}


class ScriptedModel:
    """Supply fixed model proposals while exercising actual execution and validation."""

    def __init__(self) -> None:
        """Keep one synthetic case at the model boundary at a time."""
        self.case: Scenario | None = None

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Offer the legacy routing flow the fixture's expected branch."""
        case = self.case
        assert case is not None
        if case.interaction == "confirm":
            route = LIGHT_PATH
        elif case.tool == "consultar_clima":
            route = "tools.weather"
        elif case.tool or case.interaction == "clarify":
            route = "research.web"
        else:
            route = "conversation.answer"
        return (RouteStep(route, text),)

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Provide the initial action, including a useful clarification when needed."""
        case = self.case
        assert case is not None
        if case.interaction == "clarify":
            return Clarification(case.sample.reply, "consultar_web")
        if case.interaction == "confirm":
            return ToolCall(LIGHT, {"state": "off"})
        return ToolCall(case.tool, arguments(case))

    def resolve(self, payload: Mapping[str, object]) -> JsonObject:
        """Resolve the pronoun only when the real resolver received the prior fixture turn."""
        case = self.case
        assert case is not None
        sample = case.sample
        topic, history_ids, refs = "", [], []
        if sample.reference:
            history = cast(list[JsonObject], payload["history"])
            record = next(
                (
                    item
                    for item in reversed(history)
                    if contains(str(item.get("answer", "")), (sample.subject,))
                ),
                None,
            )
            if record is None:
                raise ValueError(
                    "The fixture reference was missing from the Context Resolver input"
                )
            topic = sample.subject
            history_ids.append(record["id"])
            refs.append(
                {
                    "reference": sample.reference,
                    "value": topic,
                    "source": "conversation_history",
                    "source_id": record["id"],
                }
            )
        return {
            "resolved_message": sample.resolved or sample.input,
            "resolved_references": refs,
            "relevant_context": {"current_topic": topic, "history_ids": history_ids},
            "unresolved_references": ["other subject"]
            if case.interaction == "clarify"
            else [],
            "resumes_pending": case.name == "complete_subject"
            and payload.get("pending_request") is not None,
        }

    def policy(self, payload: Mapping[str, object]) -> JsonObject:
        """Propose an alternate search only after the first result has been assessed."""
        case = self.case
        assert case is not None
        blocking = case.interaction == "clarify"
        result: JsonObject = {
            "ambiguity": {
                "blocking": blocking,
                "missing_required_information": ["subject"] if blocking else [],
            },
            "assumptions": [],
            "risk": {"action_risk": "low", "wrong_assumption_cost": "low"},
            "reason": "Advance the scenario's requested objective.",
        }
        if blocking:
            return {
                **result,
                "decision": "clarify",
                "action": {"question": case.sample.reply},
            }
        if case.interaction == "confirm":
            return {
                **result,
                "decision": "execute_tool",
                "action": {
                    "tool": LIGHT,
                    "arguments": {"state": "off"},
                    "source_quote": case.sample.input,
                },
            }
        if case.tool:
            return {
                **result,
                "decision": "execute_tool",
                "action": {
                    "tool": case.tool,
                    "arguments": arguments(
                        case, alternative=bool(payload["prior_attempts"])
                    ),
                    "source_quote": str(payload["normalized_message"]),
                },
            }
        return {**result, "decision": "respond", "action": {"focus": case.sample.goal}}

    async def complete_structured(
        self,
        operation: str,
        system: str,
        payload: Mapping[str, object],
        schema: JsonObject,
    ) -> JsonObject:
        """Report only the stage requested by the production orchestrator."""
        case = self.case
        assert case is not None
        if operation == "context_resolver":
            return self.resolve(payload)
        if operation == "understand_intent":
            return {
                "goal": case.sample.goal,
                "intent": case.intent,
                "explicit_requirements": [case.sample.goal],
                "entities": {},
                "constraints": [],
                "preferences": [],
                "implicit_inferences": [],
            }
        if operation == "decide_policy":
            return self.policy(payload)
        if operation != "evaluate_result":
            raise ValueError("Unexpected fixture model operation")
        facts = json.dumps(payload["attempts"], ensure_ascii=False)
        met = not case.replans or "245" in facts
        if isinstance(candidate := payload.get("candidate"), str):
            met &= contains(candidate, case.sample.reply_terms)
        return {
            "goal_satisfied": met,
            "requirements_satisfied": [0] if met else [],
            "unmet_requirements": [] if met else [0],
            "reason": "Reference evidence verified."
            if met
            else "The first lookup was empty.",
            "can_replan": not met,
            "decision": "finalize" if met else "replan",
            "feedback": "" if met else "Try a different search strategy.",
            "candidate_supported": met,
        }

    async def aclose(self) -> None:
        """Close the synthetic model."""


class ScriptedWriter:
    """Produce the known reference wording from evidence supplied by the orchestrator."""

    def __init__(self, model: ScriptedModel) -> None:
        """Reuse the fixture selection at the evaluation model boundary."""
        self.model = model

    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: JsonObject | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Emit the expected fixture wording only when required tool evidence is available."""
        case = self.model.case
        assert case is not None
        if case.replans and "245" not in json.dumps(evidence):
            yield "No verified result is available."
        else:
            yield case.sample.reply

    async def aclose(self) -> None:
        """Close the synthetic reply writer."""
