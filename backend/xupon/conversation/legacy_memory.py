"""Bridge batch conversations to the shared expiring conversation history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from xupon.bootstrap.regional import message as localized
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.ports import HistoryItem, InputSource
from xupon.voice_interaction.events import EventPublisher, TurnFields

if TYPE_CHECKING:
    from xupon.conversation.legacy import AnswerWorker
    from xupon.features.people.registration import Interview


class LegacyConversationMemory:
    """Bind transient worker request IDs to persistent conversation-turn tokens."""

    def __init__(self, memory: ConversationMemory, publish: EventPublisher) -> None:
        """Attach the persistent memory and terminal publisher used by batch turns."""
        self.memory, self.publish = memory, publish
        self.request_id: int | None = None
        self.token: str | None = None
        self.answer = ""
        self.generating = self.interrupted = False
        self.last_status: tuple[str, int, int, str] | None = None
        self.routed = False

    def activate(self, request_id: int, interrupted: bool = False) -> bool:
        """Interrupt the previous request and bind a newer request ID."""
        if self.request_id is not None and request_id <= self.request_id:
            return False
        if self.generating or interrupted:
            self.interrupt()
        self.request_id, self.token = request_id, None
        self.answer = ""
        self.generating = self.interrupted = False
        return True

    def begin(
        self,
        request_id: int,
        question: str,
        *,
        include_turn_ids: bool = False,
    ) -> list[HistoryItem] | None:
        """Record the accepted question and return its preceding history."""
        if (
            request_id != self.request_id
            or self.token is not None
            or not question.strip()
        ):
            return None
        self.token, history = self.memory.begin(
            question.strip(),
            automatic_reset=not self.routed,
            worker_turn=request_id,
            include_turn_ids=include_turn_ids,
        )
        self.poll()
        from xupon.conversation.memory import requests_new_conversation

        if not self.routed and requests_new_conversation(question):
            self.publish("context_reset", session_id=self.memory.session_id)
        return history

    def accepts(self, request_id: int) -> bool:
        """Check that an asynchronous event still belongs to the current request."""
        return self.token is not None and request_id == self.request_id

    def handoff(
        self,
        fields: TurnFields,
        original: str,
        answers: AnswerWorker | None,
        speaker: dict[str, object],
        *,
        source: InputSource = "stt",
    ) -> None:
        """Record the final recognition and start the answer using its original STT text."""
        text = fields.get("text", "")
        history = self.begin(
            fields["id"],
            text,
            include_turn_ids=bool(answers and answers.supports_request_context),
        )
        if answers and history is not None:
            answers.start(
                fields["id"],
                text,
                history=history,
                conversation_id=self.memory.session_id,
                speaker=speaker,
                turn_id=self.token,
                original_message=original,
                source=source,
            )

    def apply_control(
        self, event: str, fields: TurnFields, interview: Interview
    ) -> None:
        """Apply registration, session-reset and verification events only to their owning turn."""
        if self.accepts(fields["id"]) and self.memory.active_turn(self.token):
            if event == "secret_required":
                interview.challenge_for(
                    fields["profile_id"], fields["call"], fields["session"]
                )
                self.publish(
                    "registration",
                    id=fields["id"],
                    prompt=fields["prompt"],
                    verifying=True,
                )
            elif event == "registration_started":
                self.publish("registration", id=fields["id"], prompt=interview.start())
            else:
                token = self.memory.restart_turn(self.token, fields["session_id"])
                if token:
                    self.token = token
                    self.poll()
                    self.publish("context_reset", session_id=self.memory.session_id)

    def record_sources(self, fields: TurnFields) -> None:
        """Retain public sources only for a successful search in the active turn."""
        if fields.get("phase") == "done" and self.accepts(fields["id"]):
            self.memory.note_sources(
                self.token, fields.get("sources"), fields.get("diagnostic_tool_id")
            )

    def _remember(self) -> None:
        """Write the accumulated answer or its interruption marker to the active memory record."""
        if self.token is None or not self.answer:
            return
        text = self.answer
        if self.interrupted:
            text += localized("pipeline.the_reply_was_interrupted_the_listener")
        self.memory.update(self.token, text, interrupted=self.interrupted)

    def record(self, request_id: int, phase: str, text: str = "") -> bool:
        """Accept answer progress only for the active request."""
        if not self.accepts(request_id):
            return False
        from xupon.voice_interaction.speech_output.reactions import prepare_speech

        if text:
            self.answer, _ = prepare_speech(text)
        self.generating = phase == "generating"
        if phase in ("done", "error"):
            self._remember()
        return True

    def interrupt(self, discard: bool = False, mark: bool = True) -> None:
        """Retire the current generation and optionally discard or mark its partial answer."""
        if mark:
            self.interrupted = True
        self._remember()
        if discard:
            self.token = None
            self.generating = False

    def poll(self) -> None:
        """Expire context and publish changes to the visible session state."""
        self.memory.expire()
        remaining = self.memory.remaining_seconds
        issue = self.memory.issue
        signature = (
            self.memory.session_id,
            (remaining + 59) // 60,
            len(self.memory.records),
            issue,
        )
        if signature != self.last_status:
            self.last_status = signature
            self.publish(
                "context",
                session_id=self.memory.session_id or "",
                remaining_seconds=remaining,
                turns=len(self.memory.records),
                active=remaining > 0,
                message=issue,
            )

    def reset_context(self, request_id: int) -> None:
        """Retire batch turn tokens before confirming the terminal session reset."""
        self.request_id = self.token = None
        self.answer = ""
        self.generating = self.interrupted = False
        self.memory.reset()
        self.poll()
        self.publish("session_reset", id=request_id)

    def close(self) -> None:
        """Flush the last answer and release the background memory writer."""
        if self.generating:
            self.interrupt(discard=True)
        self.memory.close()
