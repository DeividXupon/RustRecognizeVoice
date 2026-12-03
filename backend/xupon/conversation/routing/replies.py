"""Connect the turn coordinator to a text-only writer and the existing private challenge flow."""

from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from typing import Protocol

from xupon.bootstrap.regional import message
from xupon.conversation.ports import (
    AnswerError,
    HistoryItem,
    InputSource,
    StructuredReply,
)
from xupon.conversation.requests.orchestrator import RequestOrchestrator
from xupon.conversation.routing.coordinator import RouteCoordinator
from xupon.conversation.tools import ToolServices
from xupon.features.people.profiles import PeopleError
from xupon.features.people.workflow import PeopleTurn, PeopleWorkflow, SecretRequired


class TextWriter(Protocol):
    """Produce conversational wording from the user turn, authorized history and optional tool evidence."""

    def write(
        self,
        text: str,
        history: Sequence[HistoryItem],
        evidence: dict[str, object] | None = None,
        *,
        preferences: str = "",
    ) -> AsyncGenerator[str, None]:
        """Stream text for the supplied question and evidence using optional profile preferences."""
        ...

    async def aclose(self) -> None:
        """Release the writer's transport."""
        ...


class RoutedAnswers:
    """Bind independent intent and writing contracts to one streaming reply interface."""

    uses_intent_router = True
    supports_people_context = True
    supports_response_intent = True

    def __init__(
        self,
        coordinator: RouteCoordinator | RequestOrchestrator,
        writer: TextWriter,
        services: ToolServices,
        people: PeopleWorkflow | None = None,
        project: str | None = None,
        structured_reply: StructuredReply | None = None,
    ) -> None:
        """Attach tools, identity lookup and ownership of the routed services."""
        self.coordinator = coordinator
        self.writer = writer
        self.services = services
        self.people = people
        self.project = project
        self.structured_reply = structured_reply
        self.supports_request_context = isinstance(coordinator, RequestOrchestrator)

    async def stream(
        self,
        text: str,
        history: Sequence[HistoryItem] = (),
        *,
        conversation_id: str | None = None,
        turn_id: str | int | None = None,
        speaker: dict[str, object] | None = None,
        clarify: bool = False,
        on_intent: Callable[[str], None] | None = None,
        original_message: str | None = None,
        source: InputSource = "stt",
    ) -> AsyncGenerator[str | dict[str, object], None]:
        """Resolve the current speaker and stream the coordinator's text and feature progress."""
        if not text.strip():
            raise AnswerError(message("streaming.the_request_is_empty"))
        writer_history: Sequence[HistoryItem] = [
            {"role": item["role"], "text": item["text"]} for item in history
        ]
        if self.supports_request_context:
            writer_history = ()

        def replace_writer_history(selected: Sequence[HistoryItem]) -> None:
            """Give the writer the same scoped excerpts used to resolve the request."""
            nonlocal writer_history
            writer_history = selected

        def write(
            question: str, evidence: dict[str, object] | None
        ) -> AsyncGenerator[str, None]:
            """Pass writer history and authorized preferences into this turn's evidence-bound reply."""
            if person and (preferences := person.writing_preferences()):
                return self.writer.write(
                    question, writer_history, evidence, preferences=preferences
                )
            return self.writer.write(question, writer_history, evidence)

        person: PeopleTurn | None = None
        try:
            if source == "text":
                speaker = None
            if self.people is not None and not clarify:
                person = await self.people.turn(conversation_id, speaker, text, history)
            if isinstance(self.coordinator, RequestOrchestrator):
                stream = self.coordinator.stream(
                    text,
                    writer=write,
                    services=self.services,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    speaker=speaker,
                    people=person,
                    on_intent=on_intent,
                    clarify=clarify,
                    original_message=original_message,
                    history=history,
                    on_writer_history=replace_writer_history,
                    source=source,
                )
            else:
                stream = self.coordinator.stream(
                    text,
                    writer=write,
                    services=self.services,
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    speaker=speaker,
                    people=person,
                    on_intent=on_intent,
                    clarify=clarify,
                )
            async with aclosing(stream):
                async for item in stream:
                    if isinstance(item, dict) and item.get("event") == "routed_reset":
                        writer_history = ()
                    yield item
        except SecretRequired as challenge:
            if person is None:
                raise AnswerError(
                    message("people.challenge_without_profile")
                ) from challenge
            if on_intent:
                on_intent("clarify")
            prompt = message(
                "people.challenge", spoken=True, name=challenge.profile["name"]
            )
            yield {
                "event": "secret_required",
                "profile_id": challenge.profile["id"],
                "call": challenge.call,
                "session": challenge.session_id,
                "prompt": prompt,
            }
            yield prompt
        except PeopleError as error:
            raise AnswerError(str(error)) from error

    def reset_routing_context(self) -> None:
        """Invalidate pending clarifications when the active conversation expires."""
        self.coordinator.reset()

    async def aclose(self) -> None:
        """Close the coordinator, writer and owned asynchronous services."""
        try:
            await self.coordinator.aclose()
        finally:
            await self.writer.aclose()
