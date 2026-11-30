"""Stream plain text from Gemini. Tool execution and routing are owned by the conversation."""

import asyncio
import json
import re
from collections.abc import AsyncGenerator, AsyncIterable, Sequence
from contextlib import aclosing

import httpx

from xupon.adapters.auth.google.credentials import (
    CloudAuthError,
    GoogleAuth,
    get_google_auth,
)
from xupon.adapters.auth.google.project import resolve_project
from xupon.adapters.llm import sse_data as decode_sse_data
from xupon.adapters.llm.gemini.answers import MODEL, SYSTEM_INSTRUCTION, http_error
from xupon.adapters.llm.gemini.structured import structured_reply
from xupon.adapters.llm.gemini.tool_session import GeminiPayload
from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import AnswerError, HistoryItem
from xupon.conversation.routing.writing import writing_context
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    response_body,
)
from xupon.storage.spans import measure
from xupon.voice_interaction.speech_output.reactions import REACTION_INSTRUCTION


def sse_data(chunks: AsyncIterable[bytes]) -> AsyncGenerator[str, None]:
    """Decode bounded SSE records with Gemini-specific error messages."""
    return decode_sse_data(
        chunks,
        size_error=localized("streaming.gemini_s_response_exceeded_the_size"),
        event_error=localized("streaming.gemini_returned_an_invalid_streaming_event"),
    )


class GeminiTextWriter:
    """Stream visible reply text from Vertex using bounded server-sent events."""

    structured_reply = staticmethod(structured_reply)

    def __init__(
        self,
        project: str | None = None,
        voice_enabled: bool = True,
        *,
        model: str = MODEL,
        auth: GoogleAuth | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """Bind project, model, credentials and voice-aware instructions."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", model):
            raise ValueError("Invalid Gemini reply model ID")
        self.project = resolve_project(project)
        self.model = model
        self.auth = auth or get_google_auth()
        self.client = client
        self._owns_client = client is None
        self.instruction = SYSTEM_INSTRUCTION + (
            REACTION_INSTRUCTION if voice_enabled else ""
        )
        self.url = (
            f"https://aiplatform.googleapis.com/v1/projects/{self.project}/locations/global/"
            f"publishers/google/models/{model}:streamGenerateContent?alt=sse"
        )
        self.last_usage: dict[str, int] = {}
        self.last_finish_reason = ""

    def payload(self, text: str, history: Sequence[HistoryItem]) -> GeminiPayload:
        """Assemble the writer's system instruction and role-tagged conversation history."""
        contents: list[dict[str, object]] = []
        for turn in history:
            if (
                not isinstance(turn, dict)
                or turn.get("role") not in ("user", "model")
                or not isinstance(turn.get("text"), str)
            ):
                raise AnswerError(localized("gemini.history"))
            if turn["text"].strip():
                contents.append(
                    {"role": turn["role"], "parts": [{"text": turn["text"]}]}
                )
        contents.append({"role": "user", "parts": [{"text": text}]})
        return {
            "systemInstruction": {"parts": [{"text": self.instruction}]},
            "contents": contents,
            "generationConfig": {
                "responseModalities": ["TEXT"],
                "candidateCount": 1,
                "maxOutputTokens": 512,
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }

    @measure("gemini", "writer")
    async def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Stream the answer using the supplied evidence and any authorized writing preferences."""
        self.last_usage = {}
        payload = self.payload(text, history)
        instructions, request = writing_context(text, evidence, preferences)
        payload["systemInstruction"]["parts"].extend(
            {"text": instruction} for instruction in instructions
        )
        payload["contents"][-1]["parts"] = [{"text": request}]
        emitted = False
        async with aclosing(self._parts(payload)) as stream:
            async for part in stream:
                if "functionCall" in part:
                    raise AnswerError(localized("gemini.invalid"))
                fragment = part.get("text")
                if isinstance(fragment, str) and fragment and not part.get("thought"):
                    emitted = True
                    yield fragment
        if not emitted:
            raise AnswerError(localized("gemini.no_text"))

    async def _parts(
        self, payload: GeminiPayload
    ) -> AsyncGenerator[dict[str, object], None]:
        """Decode streamed candidates, track finish reasons and surface provider failures as AnswerError."""
        self.last_finish_reason = ""
        try:
            token = await self.auth.token()
            if self.client is None:
                self.client = httpx.AsyncClient(
                    timeout=httpx.Timeout(25, connect=5, pool=5),
                    follow_redirects=False,
                    limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
                )
            async with asyncio.timeout(45):
                async with self.client.stream(
                    "POST",
                    self.url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-Goog-User-Project": self.project,
                        "Accept": "text/event-stream",
                    },
                ) as response:
                    if response.status_code != 200:
                        raise AnswerError(
                            http_error(response.status_code, self.model)
                        ) from ProviderFailure(
                            {
                                "reason": "http_error",
                                **await read_error_response(response),
                            }
                        )
                    async for event in sse_data(response.aiter_bytes()):
                        if event == "[DONE]":
                            break
                        data = json.loads(event)
                        if not isinstance(data, dict):
                            raise AnswerError(
                                localized("streaming.gemini_interrupted_the_response")
                            )
                        if data.get("error"):
                            raise AnswerError(
                                localized("streaming.gemini_interrupted_the_response")
                            ) from ProviderFailure(
                                {
                                    "reason": "provider_error",
                                    **response_body(response, event.encode()),
                                }
                            )
                        if data.get("promptFeedback", {}).get("blockReason"):
                            raise AnswerError(
                                localized("gemini.blocked")
                            ) from ProviderFailure(
                                {
                                    "reason": "provider_error",
                                    **response_body(response, event.encode()),
                                }
                            )
                        usage = data.get("usageMetadata")
                        if isinstance(usage, dict):
                            self.last_usage = {
                                k: v
                                for k, v in usage.items()
                                if k.endswith("TokenCount") and type(v) is int
                            }
                        candidates = data.get("candidates") or []
                        if not candidates:
                            continue
                        candidate = candidates[0]
                        reason = candidate.get("finishReason")
                        if reason:
                            self.last_finish_reason = reason
                            if reason not in ("STOP", "MAX_TOKENS"):
                                raise AnswerError(
                                    localized("gemini.incomplete")
                                ) from ProviderFailure(
                                    {
                                        "reason": "provider_error",
                                        **response_body(response, event.encode()),
                                    }
                                )
                        for part in candidate.get("content", {}).get("parts", []):
                            if not isinstance(part, dict):
                                raise AnswerError(
                                    localized(
                                        "streaming.gemini_returned_an_invalid_response_fragment"
                                    )
                                )
                            yield part
            if not self.last_finish_reason:
                raise AnswerError(
                    localized("streaming.gemini_disconnected_before_the_reply_was")
                )
        except CloudAuthError as error:
            raise AnswerError(str(error)) from None
        except (TimeoutError, httpx.TimeoutException) as error:
            raise AnswerError(localized("gemini.timeout")) from error
        except httpx.HTTPError as error:
            raise AnswerError(localized("gemini.connection")) from error
        except (ValueError, UnicodeError, KeyError, TypeError, AttributeError):
            raise AnswerError(
                localized("streaming.gemini_returned_an_invalid_response_stream")
            ) from None

    async def aclose(self) -> None:
        """Close only the HTTP resources owned by this writer."""
        if self._owns_client and self.client is not None:
            await self.client.aclose()
