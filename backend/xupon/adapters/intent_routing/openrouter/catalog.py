"""Discover OpenRouter intent models without an account or inference calls."""

import re

import httpx

URL = "https://openrouter.ai/api/v1/models"
SCHEMA = {"max_tokens", "response_format", "structured_outputs"}
TOOLS = {"max_tokens", "tools", "tool_choice"}


def valid_id(value: str) -> bool:
    """Accept the model IDs supported by installation settings as literal path segments."""
    return len(value) <= 128 and bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.:-]*", value)
    )


def _parameters(item: dict[str, object]) -> set[str]:
    """Read only names from the provider's supported-parameter array."""
    value = item.get("supported_parameters")
    return (
        {field for field in value if isinstance(field, str)}
        if isinstance(value, list)
        else set()
    )


def models() -> list[dict[str, str]]:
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
    candidates: dict[str, str] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(
            model_id := item.get("id"), str
        ):
            continue
        architecture = item.get("architecture")
        if (
            valid_id(model_id)
            and required <= _parameters(item)
            and isinstance(architecture, dict)
            and all(
                isinstance(modalities := architecture.get(field), list)
                and "text" in modalities
                for field in ("input_modalities", "output_modalities")
            )
        ):
            name = item.get("name")
            candidates[model_id] = (
                name[:160] if isinstance(name, str) and name.strip() else model_id
            )
    ordered = sorted(candidates, key=lambda model: (not model.endswith(":free"), model))
    return [{"id": model, "name": candidates[model]} for model in ordered]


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
            parameters = _parameters(endpoint)
            choices = endpoint.get("supports_tool_choice")
            schema |= SCHEMA <= parameters
            tool_call |= (
                TOOLS <= parameters
                and isinstance(choices, dict)
                and choices.get("required") is True
            )
    return schema and tool_call
