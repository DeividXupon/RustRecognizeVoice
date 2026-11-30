"""Normalize model metadata published by Chat Completions providers."""

import re
from typing import NotRequired, TypedDict


class ModelSuggestion(TypedDict):
    """A selectable model with optional context in tokens and total parameter count."""

    id: str
    name: str
    context_tokens: NotRequired[int]
    parameters: NotRequired[int]
    free: NotRequired[bool]


# Published total parameter counts from the OpenAI gpt-oss model card.
PARAMETERS = {
    "openai/gpt-oss-20b": 20_900_000_000,
    "openai/gpt-oss-120b": 116_800_000_000,
}


def suggestion(
    model_id: str, name: object, context: object, *, free: bool = False
) -> ModelSuggestion:
    """Keep bounded names, published counts and explicit free labeling."""
    model: ModelSuggestion = {
        "id": model_id,
        "name": name.strip()[:160]
        if isinstance(name, str) and name.strip()
        else model_id,
    }
    if type(context) is int and 0 < context <= 2**53 - 1:
        model["context_tokens"] = context
    if size := PARAMETERS.get(model_id.partition(":")[0]):
        model["parameters"] = size
    if free:
        model["free"] = True
    return model


def valid_id(value: str) -> bool:
    """Accept an author and model slug as literal path segments."""
    return len(value) <= 128 and bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.:-]*", value)
    )


def parameters(item: dict[str, object]) -> set[str]:
    """Read only names from a supported-parameter array."""
    value = item.get("supported_parameters")
    return (
        {field for field in value if isinstance(field, str)}
        if isinstance(value, list)
        else set()
    )


def supports_text(architecture: object) -> bool:
    """Require text input and text output for a conversational model."""
    return isinstance(architecture, dict) and all(
        isinstance(modalities := architecture.get(field), list) and "text" in modalities
        for field in ("input_modalities", "output_modalities")
    )
