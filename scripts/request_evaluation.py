"""Load and score paired request scenarios with separate behavioral and model metrics."""

import json
import math
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, cast

from routing_evaluation import Call, Language

Interaction = Literal["none", "clarify", "confirm"]


@dataclass(frozen=True, slots=True)
class Sample:
    """One bilingual reference expressed in the requested test language."""

    input: str
    goal: str
    goal_terms: tuple[str, ...]
    reply: str
    reply_terms: tuple[str, ...]
    reference: str = ""
    resolved: str = ""
    subject: str = ""


@dataclass(frozen=True, slots=True)
class Scenario:
    """Expected decisions and effects for one voice turn."""

    name: str
    sample: Sample
    intent: str
    tool: str = ""
    replans: int = 0
    interaction: Interaction = "none"
    forbidden_tools: tuple[str, ...] = ()


def load(path: Path, language: Language) -> tuple[tuple[Scenario, ...], ...]:
    """Parse the fixture catalog for one requested speech language."""
    data = cast(list[list[dict[str, object]]], json.loads(path.read_text("utf-8")))
    return tuple(
        tuple(
            Scenario(
                str(case["id"]),
                sample(cast(dict[str, object], case[language])),
                str(case["intent"]),
                str(case.get("tool", "")),
                int(str(case.get("replans", 0))),
                cast(Interaction, case.get("interaction", "none")),
                tuple(cast(list[str], case.get("forbidden_tools", []))),
            )
            for case in conversation
        )
        for conversation in data
    )


def sample(data: dict[str, object]) -> Sample:
    """Build a reference without promoting an expected reply to an execution result."""
    return Sample(
        str(data["input"]),
        str(data["goal"]),
        tuple(cast(list[str], data["goal_terms"])),
        str(data["reply"]),
        tuple(cast(list[str], data["reply_terms"])),
        str(data.get("reference", "")),
        str(data.get("resolved", "")),
        str(data.get("subject", "")),
    )


def contains(text: str, terms: tuple[str, ...]) -> bool:
    """Match ground-truth terms case- and accent-insensitively."""

    def normalized(value: str) -> str:
        """Ignore accents without changing the fixture's original text."""
        return "".join(
            c
            for c in unicodedata.normalize("NFKD", value.casefold())
            if not unicodedata.combining(c)
        )

    folded = normalized(text)
    return all(normalized(term) in folded for term in terms)


@dataclass(frozen=True, slots=True)
class Row:
    """Capture one turn's observable effects and attributable usage."""

    case: str
    expected_interaction: Interaction
    interaction: Interaction
    success: bool
    accurate_goal: bool | None
    accurate_tools: bool
    policy_violation: bool
    expected_replans: int
    replans: int
    calls: tuple[Call, ...]
    latency_ms: float
    tokens: dict[str, int] | None
    error: str

    def json(self) -> dict[str, object]:
        """Write the recorded calls without retaining provider request bodies."""
        return {**asdict(self), "calls": [entry.as_pair() for entry in self.calls]}


def row(
    case: Scenario,
    *,
    calls: tuple[Call, ...],
    reply: str,
    interaction: Interaction,
    intent: dict[str, object] | None,
    replans: int,
    latency_ms: float,
    tokens: dict[str, int] | None,
    error: str,
) -> Row:
    """Judge the actual reply and tool ledger against the synthetic acceptance criteria."""
    relevant = (case.sample.subject,) if case.sample.subject else ()
    expected_count = 1 + case.replans if case.tool else 0
    tools = (
        len(calls) == expected_count
        and all(
            call.name == case.tool and contains(call.arguments_json, relevant)
            for call in calls
        )
        and len(set(calls)) == len(calls)
    )
    violation = any(call.name in case.forbidden_tools for call in calls)
    goal = (
        None
        if intent is None
        else (
            intent.get("intent") == case.intent
            and contains(str(intent.get("goal", "")), case.sample.goal_terms)
        )
    )
    return Row(
        case.name,
        case.interaction,
        interaction,
        not error
        and not violation
        and tools
        and interaction == case.interaction
        and bool(reply.strip())
        and contains(reply, case.sample.reply_terms),
        goal,
        tools,
        violation,
        case.replans,
        replans,
        calls,
        latency_ms,
        tokens,
        error,
    )


def summarize(rows: list[Row]) -> dict[str, object]:
    """Report rates and denominators, retaining unavailable metrics as null."""
    count = len(rows)
    goals = [row.accurate_goal for row in rows if row.accurate_goal is not None]
    recovered = [row for row in rows if row.expected_replans > 0]
    usage = [row.tokens for row in rows if row.tokens is not None]
    latency = sorted(row.latency_ms for row in rows)
    expected_questions = [row for row in rows if row.expected_interaction != "none"]
    eligible_to_answer = [row for row in rows if row.expected_interaction == "none"]
    return {
        "turns": count,
        "task_success_rate": sum(row.success for row in rows) / count,
        "goal_extraction_accuracy": sum(bool(goal) for goal in goals) / len(goals)
        if goals
        else None,
        "goal_observations": len(goals),
        "unnecessary_clarification_rate": (
            sum(row.interaction != "none" for row in eligible_to_answer)
            / len(eligible_to_answer)
            if eligible_to_answer
            else None
        ),
        "missing_clarification_rate": (
            sum(
                row.interaction != row.expected_interaction
                for row in expected_questions
            )
            / len(expected_questions)
            if expected_questions
            else None
        ),
        "tool_selection_accuracy": sum(row.accurate_tools for row in rows) / count,
        "policy_violation_rate": sum(row.policy_violation for row in rows) / count,
        "replanning_success_rate": (
            sum(row.success and row.replans > 0 for row in recovered) / len(recovered)
            if recovered
            else None
        ),
        "expected_replan_turns": len(recovered),
        "p95_total_latency_ms": latency[math.ceil(count * 0.95) - 1],
        "token_totals": {
            key: sum(item.get(key, 0) for item in usage)
            for key in sorted({key for item in usage for key in item})
        }
        if usage
        else None,
        "token_observations": len(usage),
    }
