"""Stream visible reply text from Kilo Gateway using optional bearer authentication."""

import asyncio
import json
import os
import re
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing

import httpx

from xupon.adapters.llm import sse_data
from xupon.bootstrap.regional import message, regional
from xupon.conversation.ports import AnswerError, HistoryItem
from xupon.conversation.routing.writing import writing_context
from xupon.storage import configuration
from xupon.storage.spans import measure
from xupon.voice_interaction.speech_output.reactions import REACTION_INSTRUCTION

URL = "https://ai-gateway.kilo.ai/api/v1/chat/completions"


def api_key() -> str:
    """Use the process override, a private dashboard key or anonymous access, in that order."""
    key = os.environ.get("KILO_API_KEY")
    if not key:
        try:
            with configuration.KILO_API_KEY_FILE.open(encoding="utf8") as source:
                key = source.read(4097)
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeError):
            raise ValueError(message("kilo.auth")) from None
    key = key.strip()
    if not re.fullmatch(r"[!-~]{1,4096}", key):
        raise ValueError(message("kilo.auth"))
    return key


def http_error(status: int) -> AnswerError:
    """Translate gateway failures without forwarding provider text or credentials."""
    code = {
        400: "config",
        401: "auth",
        402: "billing",
        403: "auth",
        404: "config",
        429: "quota",
    }.get(status, "unavailable")
    return AnswerError(message(f"kilo.{code}"))


class KiloTextWriter:
    """Generate reply text with the selected Kilo model, including anonymous free models."""

    def __init__(
        self,
        model: str = configuration.DEFAULT_KILO_MODEL,
        voice_enabled: bool = True,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Resolve the startup credential and retain any transport supplied by the caller."""
        self.model = model
        self.client = client
        self._owns_client = client is None
        self.headers = {"Accept": "text/event-stream"}
        if key := api_key():
            self.headers["Authorization"] = f"Bearer {key}"
        self.instruction = message(
            "assistant.prompt", spoken=True, language=regional().speech_language
        ) + (REACTION_INSTRUCTION if voice_enabled else "")
        self.last_usage: dict[str, int] = {}

    @measure("kilo", "writer")
    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Stream presented text and discard hidden reasoning and usage-only events."""
        self.last_usage = {}
        instructions, request = writing_context(text, evidence, preferences)
        messages = [
            {"role": "system", "content": "\n".join([self.instruction, *instructions])}
        ]
        for turn in history:
            if turn["text"].strip():
                messages.append(
                    {
                        "role": "assistant" if turn["role"] == "model" else "user",
                        "content": turn["text"],
                    }
                )
        messages.append({"role": "user", "content": request})
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "max_tokens": 512,
        }
        emitted = False
        async with aclosing(self._stream(payload)) as fragments:
            async for fragment in fragments:
                emitted = emitted or bool(fragment.strip())
                yield fragment
        if not emitted:
            raise AnswerError(message("kilo.no_text"))

    async def _stream(self, payload: dict[str, object]) -> AsyncGenerator[str, None]:
        """Read the bounded SSE stream and require a completed text response."""
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=httpx.Timeout(25, connect=5))
        finished = False
        invalid = message("kilo.invalid")
        try:
            async with asyncio.timeout(45):
                async with self.client.stream(
                    "POST",
                    URL,
                    json=payload,
                    headers=self.headers,
                    follow_redirects=False,
                ) as response:
                    if response.status_code != 200:
                        raise http_error(response.status_code)
                    events = sse_data(
                        response.aiter_bytes(), size_error=invalid, event_error=invalid
                    )
                    async with aclosing(events):
                        async for event in events:
                            if event == "[DONE]":
                                if finished:
                                    return
                                break
                            data = json.loads(event)
                            if not isinstance(data, dict):
                                raise AnswerError(invalid)
                            if error := data.get("error"):
                                code = (
                                    error.get("code")
                                    if isinstance(error, dict)
                                    else None
                                )
                                raise http_error(code if type(code) is int else 502)
                            self._record_usage(data.get("usage"))
                            choices = data.get("choices")
                            if not isinstance(choices, list):
                                raise AnswerError(invalid)
                            if not choices:
                                continue
                            choice = choices[0]
                            if not isinstance(choice, dict):
                                raise AnswerError(invalid)
                            delta = choice.get("delta")
                            if not isinstance(delta, dict) or delta.get("tool_calls"):
                                raise AnswerError(invalid)
                            reason = choice.get("finish_reason")
                            if reason is not None:
                                if reason not in ("stop", "length"):
                                    raise AnswerError(invalid)
                                finished = True
                            fragment = delta.get("content")
                            if isinstance(fragment, str) and fragment:
                                yield fragment
            raise AnswerError(invalid)
        except (TimeoutError, httpx.TimeoutException):
            raise AnswerError(message("kilo.timeout")) from None
        except httpx.HTTPError:
            raise AnswerError(message("kilo.unavailable")) from None
        except ValueError:
            raise AnswerError(invalid) from None

    def _record_usage(self, usage: object) -> None:
        """Keep only numeric token counts from the gateway's final usage event."""
        if isinstance(usage, dict):
            for field, label in (
                ("prompt_tokens", "promptTokenCount"),
                ("completion_tokens", "candidatesTokenCount"),
                ("total_tokens", "totalTokenCount"),
            ):
                value = usage.get(field)
                if type(value) is int and value >= 0:
                    self.last_usage[label] = value

    async def aclose(self) -> None:
        """Close the HTTP client when the writer created it."""
        if self._owns_client and self.client is not None:
            await self.client.aclose()
