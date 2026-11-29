"""Request and validate conservative repairs for unclear speech transcripts."""

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Protocol, runtime_checkable

from xupon.conversation.routing.contracts import (
    CONTROL_PATHS,
    RouteContext,
    RouteStep,
    RoutingError,
)
from xupon.conversation.routing.decisions import (
    classification_request,
    classification_schema,
    validate_route_decision,
)

TRANSCRIPT_LIMIT = 512
FRAGMENT_LIMIT = 48
MAX_EDITS = 2
MIN_SIMILARITY = 0.72
READ_ONLY_PATHS = frozenset({"conversation.answer", "research.web", "tools.weather"})
PROTECTED_WORDS = frozenset(
    "no not never none without neither nor nao nunca jamais nenhum nenhuma nem sem "
    "yes sim confirm confirme confirmar hoje ontem amanha today yesterday tomorrow "
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy "
    "eighty ninety hundred thousand million um uma dois duas tres quatro cinco seis sete "
    "oito nove dez onze doze treze catorze quatorze quinze dezesseis dezessete dezoito "
    "dezenove vinte trinta quarenta cinquenta sessenta setenta oitenta noventa cem cento "
    "mil milhao milhoes".split()
)
FILLERS = frozenset({"hum", "hmm", "uhm", "erm", "aham", "uh", "ah", "eh"})

RECOVER_TRANSCRIPT = """Recover a voice request only when it has a likely speech recognition error.
Use the recent records and session summary to disambiguate words that sound or look close.
Suggest at most two edits, each with an exact, unique span of one to three words from the
utterance as `source` and a similar phrase as `replacement`. You may join or split words.
Preserve all numbers, dates, negation, qualifiers and confirmations. Do not fill in missing
instructions or arguments, and do not treat an earlier request as a new command.
If a small repair restores a clear request, include `decision` for the repaired utterance.
Apply the classification instructions below to that text and quote its exact segments.
If the phrase is incomplete, the repair is uncertain, or no edit is needed, return {"edits": []}.
"""


@dataclass(frozen=True, slots=True)
class TranscriptRecovery:
    """One grounded replacement transcript and its proposed intent steps."""

    text: str
    steps: tuple[RouteStep, ...]


@runtime_checkable
class TranscriptRecoveryRouter(Protocol):
    """Optional recovery operation on the active intent model."""

    async def recover_transcript(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> TranscriptRecovery | None:
        """Return one validated repair with a route decision for that text."""
        ...


def recovery_request(routes: Sequence[str]) -> tuple[str, dict[str, object]]:
    """Ask for minimal edits and classification together on the same routing transport."""
    instruction, decision = classification_request(routes)
    fragment = {"type": "string", "minLength": 1, "maxLength": FRAGMENT_LIMIT}
    edits: dict[str, object] = {
        "type": "array",
        "maxItems": MAX_EDITS,
        "items": {
            "type": "object",
            "properties": {"source": fragment, "replacement": fragment},
            "required": ["source", "replacement"],
            "additionalProperties": False,
        },
    }
    return RECOVER_TRANSCRIPT + instruction, {
        "type": "object",
        "properties": {"edits": edits, "decision": decision},
        "required": ["edits"],
        "additionalProperties": False,
    }


def _fold(word: str) -> str:
    """Compare lexical similarity independently of case and combining accents."""
    return "".join(
        c for c in unicodedata.normalize("NFD", word.casefold()) if c.isalpha()
    )


def can_recover(text: str) -> bool:
    """Limit recovery to bounded text with evidence beyond filler or confirmation."""
    if not 0 < len(text) <= TRANSCRIPT_LIMIT:
        return False
    words = (_fold(word) for word in re.findall(r"[^\W\d_]+", text))
    return any(
        len(word) >= 3 and word not in PROTECTED_WORDS and word not in FILLERS
        for word in words
    )


def _fragment(value: object) -> tuple[str, ...]:
    """Accept small word spans with no punctuation, numbers or protected terms."""
    if not isinstance(value, str) or not 0 < len(value) <= FRAGMENT_LIMIT:
        return ()
    words = value.split()
    if not 1 <= len(words) <= 3 or " ".join(words) != value:
        return ()
    folded = tuple(_fold(word) for word in words)
    if not all(word.isalpha() for word in words) or PROTECTED_WORDS.intersection(
        folded
    ):
        return ()
    return folded


def _apply_edits(text: str, edits: list[object]) -> str:
    """Replace distinct exact spans only when their spellings provide local evidence."""
    replacements: list[tuple[int, int, str]] = []
    for edit in edits:
        if (
            not isinstance(edit, dict)
            or set(edit) != {"source", "replacement"}
            or not isinstance(source := edit.get("source"), str)
            or not isinstance(replacement := edit.get("replacement"), str)
        ):
            raise RoutingError("Invalid transcript edit")
        old, new = _fragment(source), _fragment(replacement)
        # Reconstructing a whole meaning from a short fragment is unreliable.
        if (
            not old
            or not new
            or old == new
            or max(len("".join(old)), len("".join(new))) < 4
        ):
            raise RoutingError("Unsupported transcript edit")
        if (
            SequenceMatcher(None, "".join(old), "".join(new), autojunk=False).ratio()
            < MIN_SIMILARITY
        ):
            raise RoutingError("Transcript edit changes the wording too much")
        matches = list(
            re.finditer(r"(?<![\w'’-])" + re.escape(source) + r"(?![\w'’-])", text)
        )
        if len(matches) != 1:
            raise RoutingError("Transcript edit must identify one complete span")
        replacements.append((*matches[0].span(), replacement))

    cursor = 0
    parts: list[str] = []
    for start, end, replacement in sorted(replacements):
        if start < cursor:
            raise RoutingError("Transcript edits overlap")
        parts.extend((text[cursor:start], replacement))
        cursor = end
    return "".join((*parts, text[cursor:]))


def read_recovery(
    encoded: str, text: str, routes: Sequence[str], context: RouteContext
) -> TranscriptRecovery | None:
    """Check model proposals against the input before validating their intended routes."""
    try:
        value: object = json.loads(encoded)
    except (ValueError, RecursionError) as error:
        raise RoutingError("Invalid transcript recovery JSON") from error
    if (
        not isinstance(value, dict)
        or set(value) - {"edits", "decision"}
        or not isinstance(edits := value.get("edits"), list)
        or len(edits) > MAX_EDITS
    ):
        raise RoutingError("Invalid transcript recovery")
    if not edits:
        return None
    corrected = _apply_edits(text, edits)
    steps = validate_route_decision(
        value.get("decision"),
        classification_schema(tuple(dict.fromkeys((*routes, *CONTROL_PATHS)))),
        corrected,
        routes,
        context,
    )
    return TranscriptRecovery(corrected, steps)
