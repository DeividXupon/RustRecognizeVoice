"""Classify intent and select branch-local functions with OpenRouter."""

import httpx

from xupon.adapters.intent_routing._chat_completions.router import (
    COMPLETION_TOKEN_LIMIT,
    ChatCompletionsIntentRouter,
)
from xupon.storage import configuration


class OpenRouterIntentRouter(ChatCompletionsIntentRouter):
    """Adapt OpenRouter's Chat Completions endpoint to the intent contract."""

    def __init__(
        self,
        model: str,
        language: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Require endpoints that support the classification or function parameters."""
        super().__init__(
            model,
            language,
            transport,
            provider="openrouter",
            url="https://openrouter.ai/api/v1/chat/completions",
            key_file=configuration.OPENROUTER_API_KEY_FILE,
            request_options={
                "max_tokens": COMPLETION_TOKEN_LIMIT,
                "provider": {"require_parameters": True},
            },
        )
