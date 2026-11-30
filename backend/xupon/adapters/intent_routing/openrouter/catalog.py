"""Discover OpenRouter intent models without an account or inference calls."""

import httpx

from xupon.adapters.intent_routing._chat_completions.catalog import (
    ModelSuggestion,
    parameters,
    suggestion,
    supports_text,
    valid_id,
)

URL = "https://openrouter.ai/api/v1/models"
SCHEMA = {"max_tokens", "response_format", "structured_outputs"}
TOOLS = {"max_tokens", "tools", "tool_choice"}


def models() -> list[ModelSuggestion]:
    """List text models advertising the parameters for classification and selection."""
    required = SCHEMA | TOOLS
    response = httpx.get(
        URL,
        params={
            "supported_parameters": ",".join(sorted(required)),
            "output_modalities": "text",
        },
        timeout=4,
    )
    payload: object = response.raise_for_status().json()
    if not isinstance(payload, dict) or not isinstance(
        data := payload.get("data"), list
    ):
        raise ValueError("Invalid OpenRouter model catalog")
    candidates: dict[str, ModelSuggestion] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(
            model_id := item.get("id"), str
        ):
            continue
        if (
            valid_id(model_id)
            and required <= parameters(item)
            and supports_text(item.get("architecture"))
        ):
            candidates[model_id] = suggestion(
                model_id,
                item.get("name"),
                item.get("context_length"),
                free=model_id.endswith(":free"),
            )
    ordered = sorted(candidates, key=lambda model: (not model.endswith(":free"), model))
    return [candidates[model] for model in ordered]


def compatible(model: str) -> bool:
    """Confirm JSON Schema and forced tool calling on the selected model's endpoints."""
    if not valid_id(model):
        raise ValueError("Invalid OpenRouter model ID")
    response = httpx.get(f"{URL}/{model}/endpoints", timeout=4)
    if response.status_code == 404:
        return False
    payload: object = response.raise_for_status().json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(
        endpoints := data.get("endpoints"), list
    ):
        raise ValueError("Invalid OpenRouter endpoints catalog")
    schema = tool_call = False
    for endpoint in endpoints:
        if isinstance(endpoint, dict):
            supported = parameters(endpoint)
            choices = endpoint.get("supports_tool_choice")
            schema |= SCHEMA <= supported
            tool_call |= (
                TOOLS <= supported
                and isinstance(choices, dict)
                and choices.get("required") is True
            )
    return schema and tool_call
