"""Generate visible Claude reply deltas from Xupon's authorized conversation context."""

from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing

import httpx

from xupon.adapters.auth.claude import invalid, messages, record, usage_counts
from xupon.adapters.llm import sse_data
from xupon.bootstrap.regional import message
from xupon.conversation.personality import reply_instruction
from xupon.conversation.ports import AnswerError, HistoryItem
from xupon.conversation.routing.writing import writing_context
from xupon.storage.claude_settings import TEXT_MODEL
from xupon.storage.provider_details import ProviderFailure
from xupon.storage.spans import measure


class ClaudeTextWriter:
    """Stream only the text Claude makes visible to the user."""

    def __init__(
        self,
        model: str = TEXT_MODEL,
        voice_enabled: bool = True,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Set the reply model and request speech directions only in voice sessions."""
        self.model = model
        self.last_usage: dict[str, int] = {}
        self._client = httpx.AsyncClient(
            transport=transport, timeout=httpx.Timeout(40, connect=5)
        )
        self.instruction = reply_instruction(voice_enabled)

    @measure("claude", "writer")
    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Finish on a complete visible reply and surface early termination to the cascade."""
        self.last_usage = {}
        instructions, request = writing_context(text, evidence, preferences)
        turns = [
            {
                "role": "assistant" if item["role"] == "model" else "user",
                "content": item["text"],
            }
            for item in history
            if item["text"].strip()
        ]
        turns.append({"role": "user", "content": request})
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": 4096,
            "stream": True,
            "messages": turns,
            "system": "\n".join([self.instruction, *instructions]),
        }
        unavailable = message("claude.unavailable")
        visible = False
        finished = False
        async with (
            messages(self._client, payload, AnswerError, 60) as response,
            aclosing(
                sse_data(
                    response.aiter_bytes(),
                    size_error=unavailable,
                    event_error=unavailable,
                )
            ) as events,
        ):
            async for event in events:
                raw = event.encode()
                data = record(response, raw, AnswerError)
                kind = data.get("type")
                delta = data.get("delta")
                if kind == "message_start" and isinstance(
                    start := data.get("message"), dict
                ):
                    self.last_usage.update(usage_counts(start.get("usage")))
                elif (
                    kind == "content_block_delta"
                    and isinstance(delta, dict)
                    and delta.get("type") == "text_delta"
                ):
                    if not isinstance(fragment := delta.get("text"), str):
                        invalid(response, raw, AnswerError, "invalid_text_delta")
                    if fragment:
                        visible = visible or bool(fragment.strip())
                        yield fragment
                elif kind == "message_delta" and isinstance(delta, dict):
                    finished = delta.get("stop_reason") in ("end_turn", "stop_sequence")
                    self.last_usage.update(usage_counts(data.get("usage")))
                elif kind == "message_stop":
                    if not finished or not visible:
                        invalid(response, raw, AnswerError, "empty_or_incomplete")
                    return
            raise AnswerError(unavailable) from ProviderFailure(
                {"reason": "incomplete_stream"}
            )

    async def aclose(self) -> None:
        """Close the Messages connection pool."""
        await self._client.aclose()
