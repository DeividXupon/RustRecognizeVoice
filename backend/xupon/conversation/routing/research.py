"""Keep public subjects and spoken alternatives grounded during web research routing."""

import re
from collections.abc import Mapping, Sequence

from xupon.conversation.routing.contracts import RouteContext
from xupon.features.research.query import QUERY_LIMIT

OPTIONS_SCHEMA: dict[str, object] = {
    "type": "array",
    "description": "For each spoken alternative supply its exact label and the public query to run if selected. Use an empty list for an open question.",
    "maxItems": 8,
    "items": {
        "type": "object",
        "properties": {
            "label": {"type": "string", "minLength": 1, "maxLength": 80},
            "consulta": {
                "type": "string",
                "minLength": 1,
                "maxLength": QUERY_LIMIT,
                "description": "Self-contained public query with the subject, this choice and applicable constraints.",
            },
        },
        "required": ["label", "consulta"],
        "additionalProperties": False,
    },
}


def public_subjects(records: RouteContext) -> set[str]:
    """Read public referents already available to this speaker's search selector."""
    subjects = set[str]()
    for record in records:
        if record.get("path") not in {
            "conversation.answer",
            "research.web",
            "tools.weather",
        }:
            continue
        if isinstance(values := record.get("subjects"), list):
            subjects.update(value for value in values if isinstance(value, str))
        if isinstance(topic := record.get("topic"), dict) and isinstance(
            subject := topic.get("subject"), str
        ):
            subjects.add(subject)
    return subjects


def spoken_options(
    question: str, options: Sequence[Mapping[str, str]]
) -> tuple[tuple[str, str], ...]:
    """Keep schema-validated queries whose labels appear as whole phrases in the spoken question."""
    return tuple(
        (option["label"], option["consulta"])
        for option in options
        if option["label"].strip()
        and option["consulta"].strip()
        and re.search(
            r"(?<!\w)" + re.escape(option["label"]) + r"(?!\w)", question, re.IGNORECASE
        )
    )
