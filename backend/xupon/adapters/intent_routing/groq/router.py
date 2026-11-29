"""Classify intent and select branch-local functions with Groq."""

import httpx

from xupon.adapters.intent_routing._chat_completions.router import (
    COMPLETION_TOKEN_LIMIT,
    ChatCompletionsIntentRouter,
)
from xupon.storage import configuration


class GroqIntentRouter(ChatCompletionsIntentRouter):
    """Adapt Groq's Chat Completions endpoint to the intent contract."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Use the installation's Groq credential and bound response token budget."""
        super().__init__(
            model,
            language,
            transport,
            provider="groq",
            url="https://api.groq.com/openai/v1/chat/completions",
            key_file=configuration.GROQ_API_KEY_FILE,
            request_options={"max_completion_tokens": COMPLETION_TOKEN_LIMIT},
        )
