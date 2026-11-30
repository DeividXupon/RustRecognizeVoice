"""List Vertex text models compatible with Xupon's Gemini request formats."""

from xupon.adapters.intent_routing._chat_completions.catalog import ModelSuggestion


def models() -> list[ModelSuggestion]:
    """Offer documented models with function calling, schema and minimal thinking."""
    return [
        {
            "id": "gemini-3.5-flash-lite",
            "name": "Gemini 3.5 Flash-Lite",
            "context_tokens": 1_048_576,
        },
        {
            "id": "gemini-3.5-flash",
            "name": "Gemini 3.5 Flash",
            "context_tokens": 1_048_576,
        },
        {
            "id": "gemini-3.1-flash-lite",
            "name": "Gemini 3.1 Flash-Lite",
            "context_tokens": 1_048_576,
        },
    ]
