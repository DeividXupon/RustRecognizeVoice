"""Combined routing and generation baseline used by the comparison benchmark."""
from __future__ import annotations

from typing import TYPE_CHECKING

from xupon.conversation.tools import Calendar, Forecast, MediaControl, Research

if TYPE_CHECKING:
    from xupon.features.people.workflow import PeopleWorkflow

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing

import httpx

from xupon.adapters.auth.google.credentials import GoogleAuth
from xupon.adapters.llm.gemini.structured import structured_reply
from xupon.adapters.llm.gemini.text import GeminiTextWriter, sse_data as sse_data
from xupon.adapters.llm.gemini.tool_session import GeminiToolSession
from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import AnswerError, HistoryItem
from xupon.conversation.tools import ToolServices


class GoogleStreamingAnswers(GeminiTextWriter):
    """Stream Gemini text and optional tool progress through the worker reply contract."""
    structured_reply = staticmethod(structured_reply)
    supports_response_intent = True
    supports_people_context = True

    def __init__(self, project: str | None = None, voice_enabled: bool = True, auth: GoogleAuth | None = None,
                 client: httpx.AsyncClient | None = None, research: Research | None = None, owns_research: bool = True,
                 play_tv: MediaControl | None = None, weather: Forecast | None = None,
                 calendar: Calendar | None = None, people: PeopleWorkflow | None = None) -> None:
        """Configure writer, tool services and ownership of injected resources."""
        super().__init__(project, voice_enabled, auth=auth, client=client)
        self.research = research
        self.play_tv = play_tv
        self.weather = weather
        self.calendar = calendar
        self.people = people
        self._owns_research = owns_research

    async def stream(
        self, text: str, history: Sequence[HistoryItem] = (), conversation_id: str | None = None,
        clarify: bool = False, on_intent: Callable[[str], None] | None = None,
        speaker: dict[str, object] | None = None, *, turn_id: str | None = None,
    ) -> AsyncGenerator[str | dict[str, object], None]:
        """Yield text deltas or tool events for one turn and close the generation stream on exit."""
        self.last_usage = {}
        self.last_finish_reason = ""
        if not isinstance(text, str) or not text.strip():
            raise AnswerError(localized("streaming.the_request_is_empty"))
        from xupon.conversation.memory import requests_new_conversation
        if requests_new_conversation(text):
            history = ()
            reset = getattr(self.research, "reset_conversation", None)
            if conversation_id and callable(reset):
                from xupon.features.research.errors import ResearchError
                try:
                    await reset(conversation_id)
                except ResearchError as error:
                    yield dict(event="notice", message=str(error), error=True)
        payload = self.payload(text, history)
        if clarify:
            if on_intent:
                on_intent("clarify")
            payload["systemInstruction"]["parts"].append({"text": (
                localized("streaming.the_user_paused_while_formulating_the")
            )})
            payload["generationConfig"]["maxOutputTokens"] = 96
        from xupon.conversation.tool_dispatch import stream_with_research
        from xupon.features.people.profiles import PeopleError
        from xupon.features.people.workflow import SecretRequired
        people_turn = None
        try:
            people_turn = await self.people.turn(conversation_id, speaker, text, history) if self.people else None
            if people_turn:
                payload['systemInstruction']['parts'].append({'text': people_turn.instruction()})
            services = ToolServices(self.research, self.play_tv, self.weather, self.calendar)
            async with aclosing(stream_with_research(services, GeminiToolSession(self, payload), conversation_id=conversation_id,
                                                     on_intent=on_intent, allow_external=not clarify,
                                                     people=people_turn)) as stream:
                async for item in stream:
                    yield item
        except SecretRequired as challenge:
            if people_turn is None:
                raise AnswerError(localized("gemini.invalid")) from challenge
            if on_intent:
                on_intent('clarify')
            prompt = localized("people.challenge", spoken=True, name=challenge.profile["name"])
            yield dict(event='secret_required', profile_id=challenge.profile['id'],
                       call=challenge.call, session=people_turn.session_id, prompt=prompt)
            yield prompt
        except PeopleError as error:
            raise AnswerError(str(error)) from error

    async def aclose(self) -> None:
        """Release owned tools and the underlying writer transport."""
        try:
            await super().aclose()
        finally:
            if self.research is not None and self._owns_research:
                await self.research.aclose()
            if self.play_tv is not None and self._owns_research:
                await self.play_tv.aclose()
