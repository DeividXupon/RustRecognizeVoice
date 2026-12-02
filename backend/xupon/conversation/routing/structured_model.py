"""Validate domain JSON exchanged with the configured intent model."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from jsonschema import Draft202012Validator

from xupon.conversation.routing.contracts import RoutingError


@dataclass(slots=True)
class ModelUsage:
    """Hold normalized counters for one structured transport attempt."""

    last_usage: dict[str, int] = field(default_factory=dict)


def structured_input(operation: str, payload: Mapping[str, object]) -> str:
    """Encode one provider-independent message with a valid operation identifier."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", operation):
        raise RoutingError("Invalid structured operation name")
    try:
        return json.dumps(dict(payload), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as problem:
        raise RoutingError("Invalid structured operation input") from problem


def structured_result(value: object, schema: dict[str, object]) -> dict[str, object]:
    """Decode and validate the full result locally without logging model content."""
    try:
        decoded: object = json.loads(value) if isinstance(value, str) else value
        if not isinstance(decoded, dict):
            raise RoutingError("Expected a structured result object")
        # Native tool arguments and decoded JSON must both contain finite JSON values.
        json.dumps(decoded, allow_nan=False)
        if not Draft202012Validator(schema).is_valid(decoded):
            raise RoutingError("Structured result did not match its schema")
    except (TypeError, ValueError, RecursionError) as problem:
        raise RoutingError("Invalid structured result JSON") from problem
    return cast(dict[str, object], decoded)
