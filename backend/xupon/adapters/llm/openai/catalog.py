"""Offer documented text models supporting native tools and streamed responses."""

from xupon.adapters.intent_routing._chat_completions.catalog import ModelSuggestion
from xupon.storage.openai_settings import ROUTER_MODEL, TEXT_MODEL


def models() -> list[ModelSuggestion]:
    """Suggest compatible model IDs without exposing credentials or querying the account."""
    return [
        {"id": TEXT_MODEL, "name": "GPT-5.4 mini"},
        {"id": ROUTER_MODEL, "name": "GPT-5.4 nano"},
    ]
