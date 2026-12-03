"""Apply input results and admit accepted questions into conversation memory."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from xupon.conversation.memory import requests_new_conversation
from xupon.conversation.ports import HistoryItem
from xupon.voice_interaction.events import turn_fields
from xupon.voice_interaction.turns.state import Turn

if TYPE_CHECKING:
    from xupon.voice_interaction.turns.pipeline import Conversation


def clean_question(text: str) -> str:
    """Strip a repeated wake word at the start of a recognized question."""
    return re.sub(r"^xupon\b[\s,:;.!?]*", "", text.strip(), flags=re.IGNORECASE).strip()


def submit_text(self: Conversation, text: str) -> bool:
    """Admit a typed message without starting audio capture or identifying a speaker."""
    if (
        self.stopped
        or not self.answers_enabled
        or self.interview.step
        or not text.strip()
    ):
        return False
    self._begin_turn("text")
    self._transcription("transcription", id=self.id, phase="done", text=text)
    return True


def reset_context(self: Conversation) -> None:
    """Retire capture and reply ownership before acknowledging a blank conversation."""
    self.accept_results = self.response_active = self.rearm_pending = False
    self.runtime.cancel()
    if self.speakers:
        self.speakers.cancel()
    self.transcriber.close()
    self.transcriber.input_lost()
    self.interview.reset()
    if self.metrics:
        self.metrics.finish("interrupted")
        self.metrics = None
    self.memory_token = None
    self.question = self.answer = ""
    self._end_listening()
    self.memory.reset()
    self._context_event()
    self.emit("session_reset", id=self.id)


def apply_transcription(self: Conversation, event: str, **raw_fields: object) -> None:
    """Apply transcription events to the current turn, including private interview and reply handling."""
    fields = turn_fields(raw_fields)
    if fields.get("id") != self.id or self.metrics is None:
        return
    if event == "speaker":
        self.speaker_state.update(
            phase=fields.get("phase", "idle"),
            speaker_id=fields.get("speaker_id", ""),
        )
    if event == "listening_feedback":
        if self.interview.step:
            return
        request_id, revision = self.id, fields["revision"]

        def valid() -> bool:
            """Recheck ownership before starting delayed listening feedback."""
            capture = self.transcriber.capture
            return (
                self.id == request_id
                and not self.voice_cancelled
                and capture is not None
                and not capture.done
                and capture.voice_revision == revision
                and not capture.candidate_ms
            )

        self.runtime.attention(request_id, fields["reason"], valid)
        return
    if event != "transcription":
        self.emit(event, **fields)
        return
    phase = fields.get("phase")
    local = None
    if self.answers_enabled and not self.typed:
        local = self.interview.transcription(
            fields,
            self.speaker_state,
            self.memory.active_session_id,
            self.emit,
            routed=self.routed,
        )
    if local is not None:
        self.emit(event, **fields)
        self.response_active = True
        if local:
            self.runtime.start(Turn(self.id, "", [], self.metrics, local_reply=local))
        return
    if phase == "done":
        if self.memory_token is not None:
            return  # A repeated final for the same turn must not create another question.
        # Strip a repeated wake word in the continuation window before routing the request.
        original = fields.get("text", "")
        text = original.strip() if self.typed else clean_question(original)
        fields["text"] = text
        if original and not text:
            # _complete() closes capture after this callback. Restart on the next poll to grant
            # the full initial wait.
            self.metrics.finish("wake_repeated")
            self.rearm_pending = True
            return
    self.emit(event, **fields)
    if phase == "transcribing" and self.metrics:
        self.metrics.mark("turn_end")
    elif phase == "done":
        if not self.typed:
            self.metrics.mark("stt_final")
        self.question = fields.get("text", "")
        history: list[HistoryItem] = []
        if self.question:
            self.memory_token, history = self.memory.begin(
                self.question,
                automatic_reset=not self.routed,
                worker_turn=self.id,
                include_turn_ids=getattr(
                    getattr(self.runtime, "answers", None),
                    "supports_request_context",
                    False,
                )
                is True,
            )
            self._context_event()

            if not self.routed and requests_new_conversation(self.question):
                self.emit("context_reset", session_id=self.memory.session_id)
        if self.question and self.answers_enabled:
            from xupon.voice_interaction.speech_input.transcription import (
                unfinished_thought,
            )

            # STT may correct a partial only in the final result, or capture may hit another
            # limit before hesitation expires. Resolve the final text before scheduling a
            # generic waiting cue.
            clarify = not self.typed and (
                fields.get("endpoint_reason") == "hesitation"
                or (not self.routed and unfinished_thought(self.question))
            )
            self.response_active = True
            self.runtime.start(
                Turn(
                    self.id,
                    self.question,
                    history,
                    self.metrics,
                    conversation_id=self.memory.session_id,
                    speaker=self.speaker_state,
                    clarify=clarify,
                    memory_token=self.memory_token,
                    original_message=original,
                    source="text" if self.typed else "stt",
                )
            )
        else:
            self.metrics.finish("empty" if not self.question else "transcription_only")
            self._end_listening()
    elif phase == "error":
        self.metrics.finish("transcription_error")
        self._end_listening()
        if self.voice_enabled and not self.voice_cancelled:
            self.runtime.notify_error(Turn(self.id, "", [], self.metrics))
