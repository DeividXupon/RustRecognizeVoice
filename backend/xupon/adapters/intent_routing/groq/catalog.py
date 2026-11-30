"""List Groq models that accept the intent router's two request formats."""

import httpx

from xupon.adapters.intent_routing._chat_completions.catalog import (
    ModelSuggestion,
    suggestion,
)
from xupon.adapters.intent_routing._chat_completions.router import api_key
from xupon.storage import configuration

URL = "https://api.groq.com/openai/v1/models"
# Groq's model records report availability. Its Structured Outputs and Tool Use
# guides identify general-purpose models supporting both request formats.
SUPPORTED = {
    "openai/gpt-oss-20b": "GPT-OSS 20B",
    "openai/gpt-oss-120b": "GPT-OSS 120B",
    "qwen/qwen3.8-27b": "Qwen 3.8 27B",
    "meta-models/muse-spark-open": "Muse Spark Open",
}


def models() -> list[ModelSuggestion]:
    """Use documented models before setup and restrict them to active IDs with a key."""
    active = set(SUPPORTED)
    if key := api_key("groq", configuration.GROQ_API_KEY_FILE):
        response = httpx.get(URL, headers={"Authorization": f"Bearer {key}"}, timeout=4)
        payload: object = response.raise_for_status().json()
        if not isinstance(payload, dict) or not isinstance(
            data := payload.get("data"), list
        ):
            raise ValueError("Invalid Groq model catalog")
        active = {
            model_id
            for item in data
            if isinstance(item, dict)
            and isinstance(model_id := item.get("id"), str)
            and item.get("active", True) is True
        }
    return [
        suggestion(key, name, 131_072)
        for key, name in SUPPORTED.items()
        if key in active
    ]
