"""Offer Claude models compatible with Messages and native tools."""

from xupon.adapters.intent_routing._chat_completions.catalog import ModelSuggestion
from xupon.storage.claude_settings import TEXT_MODEL, ROUTER_MODEL


def models() -> list[ModelSuggestion]:
    """Return editable model suggestions without requiring a configured credential."""
    return [
        {"id": ROUTER_MODEL, "name": "Claude Haiku 5.5"},
        {"id": TEXT_MODEL, "name": "Claude Sonnet 5.5"},
        {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    ]
