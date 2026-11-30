"""Generate a batch reply with Gemini and deliver tool results to the legacy conversation."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Sequence
from contextlib import aclosing
from typing import TYPE_CHECKING

import requests

from xupon.adapters.auth.google.credentials import get_google_auth
from xupon.adapters.auth.google.project import resolve_project
from xupon.adapters.llm.gemini.structured import structured_reply
from xupon.bootstrap.regional import message as phrase, regional
from xupon.conversation.ports import (
    AnswerError,
    Cancelled,
    HistoryItem,
    JSONValue,
    ReplyContext,
)
from xupon.conversation.tools import Calendar, Forecast, Research
from xupon.storage.configuration import DEFAULT_GEMINI_MODEL
from xupon.storage.provider_details import ProviderFailure, read_sync_error_response
from xupon.voice_interaction.speech_output.reactions import REACTION_INSTRUCTION

if TYPE_CHECKING:
    from xupon.features.people.workflow import PeopleWorkflow

MODEL = DEFAULT_GEMINI_MODEL
SYSTEM_INSTRUCTION = phrase(
    "assistant.prompt", spoken=True, language=regional().speech_language
)


def http_error(status: int, model: str = MODEL) -> str:
    """Map a Vertex HTTP status to a local message without exposing the remote response."""
    if status == 401:
        return phrase("gemini.auth_expired")
    if status == 403:
        return phrase("gemini.permission")
    if status == 404:
        return phrase("gemini.unknown_model", model=model)
    if status == 429:
        return phrase("gemini.quota")
    if status == 400:
        return phrase("gemini.config")
    return phrase("gemini.unavailable")


def parse_response(data: object) -> tuple[str, str]:
    """Extract usable candidate text and completion metadata, rejecting malformed or blocked output."""
    if not isinstance(data, dict):
        raise AnswerError(phrase("gemini.invalid"))
    if data.get("promptFeedback", {}).get("blockReason"):
        raise AnswerError(phrase("gemini.blocked"))
    candidates = data.get("candidates") or []
    if not candidates:
        raise AnswerError(phrase("gemini.no_text"))
    candidate = candidates[0]
    reason = candidate.get("finishReason")
    if reason not in ("STOP", "MAX_TOKENS"):
        raise AnswerError(phrase("gemini.incomplete"))
    parts = candidate.get("content", {}).get("parts", [])
    text = "".join(
        part["text"]
        for part in parts
        if isinstance(part.get("text"), str) and not part.get("thought")
    ).strip()
    if not text:
        raise AnswerError(phrase("gemini.no_text"))
    message = phrase("gemini.truncated") if reason == "MAX_TOKENS" else ""
    return text, message


class GoogleAnswers:
    """Generate batch Gemini replies and optionally coordinate the configured tool services."""

    structured_reply = staticmethod(structured_reply)
    supports_people_context = True

    def __init__(
        self,
        project: str | None = None,
        voice_enabled: bool = True,
        research: Research | None = None,
        weather: Forecast | None = None,
        calendar: Calendar | None = None,
        people: PeopleWorkflow | None = None,
    ) -> None:
        """Bind project and tools and choose speech-aware writing instructions."""
        self.project = resolve_project(project)
        self.voice_enabled = voice_enabled
        self.research = research
        self.weather = weather
        self.calendar = calendar
        self.people = people
        self.supports_research = any(
            tool is not None for tool in (research, weather, calendar)
        )
        self.instruction = SYSTEM_INSTRUCTION + (
            REACTION_INSTRUCTION if voice_enabled else ""
        )
        self.url = (
            "https://aiplatform.googleapis.com/v1/projects/"
            f"{self.project}/locations/global/publishers/google/models/{MODEL}:generateContent"
        )

    def generate(
        self,
        text: str,
        cancelled: threading.Event,
        history: Sequence[HistoryItem] = (),
        on_research: Callable[[dict[str, object]], None] | None = None,
        conversation_id: str | None = None,
        speaker: dict[str, object] | None = None,
        *,
        turn_id: str | None = None,
    ) -> tuple[str, str]:
        """Return reply text and a displayable completion notice for one request. Observe cancellation during generation."""
        if cancelled.is_set():
            raise Cancelled()
        if self.supports_research:
            return asyncio.run(
                self._generate_with_research(
                    text,
                    cancelled,
                    history,
                    on_research,
                    conversation_id=conversation_id,
                    speaker=speaker,
                )
            )
        contents = []
        for turn in history:
            if (
                not isinstance(turn, dict)
                or turn.get("role") not in ("user", "model")
                or not isinstance(turn.get("text"), str)
            ):
                raise AnswerError(phrase("gemini.history"))
            if turn["text"].strip():
                contents.append(
                    {"role": turn["role"], "parts": [{"text": turn["text"]}]}
                )
        contents.append({"role": "user", "parts": [{"text": text}]})
        try:
            token = get_google_auth().access_token()
        except RuntimeError as error:
            raise AnswerError(phrase("gemini.login")) from error
        if cancelled.is_set():
            raise Cancelled()
        payload: dict[str, JSONValue] = {
            "systemInstruction": {"parts": [{"text": self.instruction}]},
            "contents": contents,
            "generationConfig": {
                "responseModalities": ["TEXT"],
                "candidateCount": 1,
                "maxOutputTokens": 512,
                "thinkingConfig": {"thinkingLevel": "MINIMAL"},
            },
        }
        try:
            # Each final transcript starts one request. Automatic retries could generate a second
            # answer.
            with requests.post(
                self.url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Goog-User-Project": self.project,
                },
                timeout=(5, 25),
                allow_redirects=False,
            ) as response:
                if cancelled.is_set():
                    raise Cancelled()
                if response.status_code != 200:
                    raise AnswerError(
                        http_error(response.status_code)
                    ) from ProviderFailure(
                        {
                            "reason": "http_error",
                            **read_sync_error_response(response, credentials=(token,)),
                        }
                    )
                return parse_response(response.json())
        except requests.Timeout as error:
            raise AnswerError(phrase("gemini.timeout")) from error
        except requests.RequestException as error:
            raise AnswerError(phrase("gemini.connection")) from error
        except (ValueError, TypeError, AttributeError, KeyError) as error:
            raise AnswerError(phrase("gemini.invalid")) from error

    async def _generate_with_research(
        self,
        text: str,
        cancelled: threading.Event,
        history: Sequence[HistoryItem],
        on_research: Callable[[dict[str, object]], None] | None,
        conversation_id: str | None = None,
        speaker: dict[str, object] | None = None,
    ) -> tuple[str, str]:
        """Collect streamed text and forward tool progress to the batch caller."""
        from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers

        api = GoogleStreamingAnswers(
            self.project,
            voice_enabled=self.voice_enabled,
            research=self.research,
            owns_research=False,
            weather=self.weather,
            calendar=self.calendar,
            people=self.people,
        )

        async def collect() -> tuple[str, str]:
            """Close the temporary streaming client when collection finishes or is cancelled."""
            result = []
            context: ReplyContext = {}
            if conversation_id:
                context["conversation_id"] = conversation_id
            if speaker is not None:
                context["speaker"] = speaker
            async with aclosing(api.stream(text, history, **context)) as stream:
                async for item in stream:
                    if cancelled.is_set():
                        raise Cancelled()
                    if isinstance(item, dict):
                        if on_research:
                            on_research(item)
                    else:
                        result.append(item)
            return "".join(result), ""

        task = asyncio.create_task(collect())
        try:
            while not task.done():
                if cancelled.is_set():
                    raise Cancelled()
                await asyncio.wait((task,), timeout=0.05)
            return await task
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await api.aclose()

    def close(self) -> None:
        """Release tool services owned by this batch generator."""
        if self.research is not None:
            self.research.close()
