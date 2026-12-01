"""Classify intent and select branch-local functions with OpenAI."""

import httpx

from xupon.adapters.auth.openai import API
from xupon.adapters.intent_routing._chat_completions.router import (
    COMPLETION_TOKEN_LIMIT,
    ChatCompletionsIntentRouter,
)
from xupon.storage import configuration


class OpenAIIntentRouter(ChatCompletionsIntentRouter):
    """Adapt OpenAI's Chat Completions endpoint to the intent contract."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Use the installation's OpenAI credential and bound response token budget."""
        super().__init__(
            model,
            language,
            transport,
            provider="openai",
            url=f"{API}/chat/completions",
            key_file=configuration.OPENAI_API_KEY_FILE,
            request_options={"max_completion_tokens": COMPLETION_TOKEN_LIMIT},
        )
