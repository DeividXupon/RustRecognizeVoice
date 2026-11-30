"""Read the public Kilo Gateway catalog for writing and intent routing."""

from functools import lru_cache
from time import monotonic

import httpx

from xupon.adapters.intent_routing._chat_completions.catalog import (
    ModelSuggestion,
    parameters,
    suggestion,
    supports_text,
    valid_id,
)

URL = "https://ai-gateway.kilo.ai/api/v1/models"
INTENT = {"max_tokens", "response_format", "structured_outputs", "tool_choice", "tools"}


@lru_cache(maxsize=2)
def _catalog(bucket: int) -> list[object]:
    """Share a public fetch across both selectors for up to five minutes."""
    payload: object = httpx.get(URL, timeout=4).raise_for_status().json()
    if not isinstance(payload, dict) or not isinstance(
        data := payload.get("data"), list
    ):
        raise ValueError("Invalid Kilo model catalog")
    return data


def models(*, intent: bool) -> list[ModelSuggestion]:
    """Require tool and schema support only for the intent selector."""
    candidates: dict[str, ModelSuggestion] = {}
    for item in _catalog(int(monotonic() // 300)):
        if (
            isinstance(item, dict)
            and isinstance(model_id := item.get("id"), str)
            and valid_id(model_id)
            and supports_text(item.get("architecture"))
            and (not intent or INTENT <= parameters(item))
        ):
            candidates[model_id] = suggestion(
                model_id,
                item.get("name"),
                item.get("context_length"),
                free=item.get("isFree") is True,
            )
    return sorted(
        candidates.values(),
        key=lambda model: (not model.get("free", False), model["id"]),
    )
