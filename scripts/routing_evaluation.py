"""Decode immutable bilingual dialogue fixtures and score observed routing decisions and effects."""

import json
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Language = Literal["en", "pt"]


@dataclass(frozen=True)
class Call:
    """A recorded tool call normalized for deterministic fixture comparisons."""
    name: str
    arguments_json: str

    @classmethod
    def capture(cls, name: str, arguments: dict[str, object]) -> "Call":
        """Capture the name and normalized arguments from one observed invocation."""
        # The optional empty country code has the same meaning as omitting that field.
        args = dict(arguments)
        if name == "consultar_clima" and args.get("pais") == "":
            del args["pais"]
        return cls(name, json.dumps(args, sort_keys=True, ensure_ascii=False, allow_nan=False))

    def as_pair(self) -> list[object]:
        """Serialize the call as the name/arguments pair used in evaluation reports."""
        return [self.name, json.loads(self.arguments_json)]


@dataclass(frozen=True)
class FixtureTurn:
    """Expected paths, calls and behavior for one bilingual dialogue turn."""
    en: str
    pt: str
    reply_en: str
    reply_pt: str
    routes: tuple[str, ...]
    calls: tuple[Call, ...]
    clarify: bool

    def transcript(self, language: Language) -> tuple[str, str]:
        """Select the language-specific wording and expected reply for this fixture."""
        return (self.en, self.reply_en) if language == "en" else (self.pt, self.reply_pt)


Dialogues = tuple[tuple[FixtureTurn, ...], ...]


def load_dialogues(path: Path) -> Dialogues:
    """Decode the fixture collection and validate expected routing evidence before running models."""
    def turn(raw: object) -> FixtureTurn:
        """Validate one fixture turn and construct immutable expected calls."""
        if not isinstance(raw, dict):
            raise ValueError("Expected a dialogue turn")
        texts = [raw.get(key) for key in ("en", "pt", "reply_en", "reply_pt")]
        if any(not isinstance(text, str) or not text.strip() for text in texts):
            raise ValueError("Each fixture turn needs both questions and both reference replies")
        routes = raw.get("routes")
        if not isinstance(routes, list) or not routes or not all(isinstance(route, str) for route in routes):
            raise ValueError("Expected labeled intent paths")
        calls: list[Call] = []
        if not isinstance(raw.get("calls"), list):
            raise ValueError("Expected labeled tool calls")
        for entry in raw["calls"]:
            if not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str) or not isinstance(entry[1], dict):
                raise ValueError("Expected [tool_name, arguments]")
            calls.append(Call.capture(entry[0], entry[1]))
        clarify = raw.get("clarify", False)
        if type(clarify) is not bool:
            raise ValueError("Expected a boolean clarification label")
        return FixtureTurn(str(texts[0]), str(texts[1]), str(texts[2]), str(texts[3]), tuple(routes), tuple(calls), clarify)

    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw or any(not isinstance(dialogue, list) or not dialogue for dialogue in raw):
        raise ValueError("Expected a list of nonempty dialogues")
    return tuple(tuple(turn(entry) for entry in dialogue) for dialogue in raw)


@dataclass(frozen=True)
class Observation:
    """Captured outcome and timings for one evaluated turn."""
    dialogue: int
    turn: int
    expected: FixtureTurn
    routes: tuple[str, ...]
    calls: tuple[Call, ...]
    classified: tuple[tuple[str, ...], ...]
    clarified: bool
    error: str
    first_audio_ms: float | None

    def report(self) -> dict[str, object]:
        """Convert the observation and expected evidence to a serializable report row."""
        return {"dialogue": self.dialogue, "turn": self.turn, "routes": self.routes,
                "classification_attempts": self.classified, "expected_routes": self.expected.routes,
                "calls": [call.as_pair() for call in self.calls],
                "expected_calls": [call.as_pair() for call in self.expected.calls],
                "clarified": self.clarified, "expected_clarify": self.expected.clarify,
                "error": self.error, "first_audio_ms": self.first_audio_ms}


def score(cases: list[Observation]) -> dict[str, object]:
    """Aggregate correctness, clarification and timing metrics across observations."""
    successes = [row for row in cases if not row.error]
    latency = sorted(row.first_audio_ms for row in successes if row.first_audio_ms is not None)
    extra = sum((Counter(row.calls) - Counter(row.expected.calls)).total() for row in cases)
    missed = sum((Counter(row.expected.calls) - Counter(row.calls)).total() for row in cases)
    return {
        "turns": len(cases),
        "correct_paths": sum(row.routes == row.expected.routes for row in successes),
        "correct_ordered_calls_and_arguments": sum(row.calls == row.expected.calls for row in successes),
        "correct_turns": sum((row.routes, row.calls, row.clarified) ==
                             (row.expected.routes, row.expected.calls, row.expected.clarify) for row in successes),
        "unexpected_or_duplicate_calls": extra, "missed_calls": missed,
        "unnecessary_clarifications": sum(row.clarified and not row.expected.clarify for row in cases),
        "missed_clarifications": sum(row.expected.clarify and not row.clarified for row in cases),
        "errors": dict(Counter(row.error for row in cases if row.error)),
        "p95_first_audio_ms": latency[math.ceil(len(latency) * .95) - 1] if latency else None,
        "audio_turns": len(latency),
    }
