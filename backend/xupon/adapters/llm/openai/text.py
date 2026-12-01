"""Generate reply text with an independent, stateless OpenAI Responses stream."""

import asyncio
import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing

import httpx

from xupon.adapters.auth.openai import API, headers
from xupon.adapters.llm import sse_data
from xupon.bootstrap.regional import message
from xupon.conversation.personality import reply_instruction
from xupon.conversation.ports import AnswerError, HistoryItem
from xupon.conversation.routing.writing import writing_context
from xupon.storage.openai_settings import TEXT_MODEL
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    response_body,
)
from xupon.storage.spans import measure


class OpenAITextWriter:
    """Stream visible output deltas and keep household history under Xupon's control."""

    def __init__(
        self,
        model: str = TEXT_MODEL,
        voice_enabled: bool = True,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create a reusable client without opening a connection or requiring a key."""
        self.model = model
        self.last_usage: dict[str, int] = {}
        self._client = httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(30, connect=5)
        )
        self.instruction = reply_instruction(voice_enabled)

    @measure("openai", "writer")
    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Send bounded routing context and yield only visible response text."""
        self.last_usage = {}
        instructions, request = writing_context(text, evidence, preferences)
        turns = [
            {
                "role": "assistant" if turn["role"] == "model" else "user",
                "content": turn["text"],
            }
            for turn in history
            if turn["text"].strip()
        ]
        turns.append({"role": "user", "content": request})
        payload = {
            "model": self.model,
            "input": turns,
            "instructions": "\n".join([self.instruction, *instructions]),
            "stream": True,
            "store": False,
        }
        unavailable = message("openai.unavailable")
        visible = False
        try:
            async with (
                asyncio.timeout(45),
                self._client.stream(
                    "POST",
                    f"{API}/responses",
                    headers=headers(AnswerError),
                    json=payload,
                ) as response,
            ):
                if not response.is_success:
                    raise AnswerError(unavailable) from ProviderFailure(
                        {"reason": "http_error", **await read_error_response(response)}
                    )
                async with aclosing(
                    sse_data(
                        response.aiter_bytes(),
                        size_error=unavailable,
                        event_error=unavailable,
                    )
                ) as events:
                    async for event in events:
                        try:
                            data: object = json.loads(event)
                        except ValueError:
                            data = None
                        if not isinstance(data, dict) or data.get("type") in (
                            "error",
                            "response.failed",
                            "response.incomplete",
                        ):
                            raise AnswerError(unavailable) from ProviderFailure(
                                {
                                    "reason": "invalid_response",
                                    **response_body(response, event.encode()),
                                }
                            )
                        if data.get("type") in (
                            "response.output_text.delta",
                            "response.refusal.delta",
                        ):
                            delta = data.get("delta")
                            if not isinstance(delta, str):
                                raise AnswerError(unavailable) from ProviderFailure(
                                    {
                                        "reason": "invalid_delta",
                                        **response_body(response, event.encode()),
                                    }
                                )
                            if delta:
                                visible = visible or bool(delta.strip())
                                yield delta
                        if data.get("type") == "response.completed":
                            result = data.get("response")
                            if (
                                not visible
                                or not isinstance(result, dict)
                                or result.get("status") != "completed"
                            ):
                                raise AnswerError(unavailable) from ProviderFailure(
                                    {
                                        "reason": "empty_or_incomplete",
                                        **response_body(response, event.encode()),
                                    }
                                )
                            usage = result.get("usage")
                            if isinstance(usage, dict):
                                for key, label in (
                                    ("input_tokens", "promptTokenCount"),
                                    ("output_tokens", "candidatesTokenCount"),
                                    ("total_tokens", "totalTokenCount"),
                                ):
                                    if (
                                        type(count := usage.get(key)) is int
                                        and count >= 0
                                    ):
                                        self.last_usage[label] = count
                            return
                raise AnswerError(unavailable) from ProviderFailure(
                    {"reason": "incomplete_stream"}
                )
        except (TimeoutError, httpx.HTTPError) as error:
            raise AnswerError(unavailable) from error

    async def aclose(self) -> None:
        """Release the transport on installation shutdown or a configuration change."""
        await self._client.aclose()
