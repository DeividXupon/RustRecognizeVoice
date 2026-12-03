"""Own the active conversation turn, follow-up window and capture lifecycle."""

from __future__ import annotations

import math
import queue
import time
from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING, Protocol

from xupon.bootstrap.regional import message as localized
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.ports import ReplyGenerator
from xupon.features.people.identification import SpeakerRecognizer
from xupon.voice_interaction.capture.onset import SpeechOnset
from xupon.voice_interaction.events import EventPublisher, TurnFields, turn_fields
from xupon.voice_interaction.speech_input.ports import SpeechRecognizer
from xupon.voice_interaction.speech_output.output import ConversationDevice
from xupon.voice_interaction.speech_output.ports import SpeechSynthesizer
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank
from xupon.voice_interaction.turns.configuration import (
    PipelineConfig as PipelineConfig,
)
from xupon.voice_interaction.turns.configuration import (
    load_config as load_config,
)
from xupon.voice_interaction.turns import input_updates
from xupon.voice_interaction.turns.response import ResponseRuntime
from xupon.voice_interaction.turns.state import Metrics, Turn

if TYPE_CHECKING:
    from xupon.voice_interaction.speech_input.transcription import CommandTranscriber


class TranscriberFactory(Protocol):
    """Create the capture coordinator with the endpointing mode selected for this pipeline."""

    def __call__(
        self, api: SpeechRecognizer, publish: EventPublisher, /, *, smart_turn: bool
    ) -> CommandTranscriber:
        """Bind the streaming recognizer and emit each state change to the current conversation."""
        ...


class Conversation:
    """Own turn identity, capture state and the follow-up listening window."""

    def __init__(
        self,
        emit: EventPublisher,
        host: ConversationDevice,
        speech_api: SpeechRecognizer,
        answers: ReplyGenerator | None = None,
        voice: SpeechSynthesizer | None = None,
        bank: WaitingAudioBank | None = None,
        config: PipelineConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        transcriber_factory: TranscriberFactory | None = None,
        onset: SpeechOnset | None = None,
        speaker_api: SpeakerRecognizer | None = None,
        memory: ConversationMemory | None = None,
    ) -> None:
        """Wire one conversation to its devices, turn memory and optional identity, writer and voice services."""
        from xupon.conversation.memory import from_config
        from xupon.voice_interaction.speech_input.observed import transcriber

        self.emit, self.host, self.clock = emit, host, clock
        self.config = config or load_config()
        self.results: queue.Queue[tuple[str, TurnFields]] = queue.Queue(maxsize=512)
        self.memory = memory if memory is not None else from_config(self.config)
        self.memory_token: str | None = None
        self.last_context: tuple[str, int, int, str] | None = None
        self.id = self.sequence = 0
        self.speaker_state: dict[str, object] = {"phase": "idle", "speaker_id": ""}
        self.question = self.answer = ""
        self.typed = False
        self.response_active = False
        self.remembered = False
        self.voice_cancelled = False
        self.accept_results = True
        self.rearm_pending = False
        self.metrics: Metrics | None = None
        self.followup_deadline: float | None = None
        self.farewell_eligible = False
        self.farewell_kind: str | None = "answered"
        self.last_window: int | None = None
        self.last_voice_ms = 0
        self.onset = onset or SpeechOnset()
        if transcriber_factory:
            self.transcriber = transcriber_factory(
                speech_api, self._transcription, smart_turn=True
            )
        else:
            self.transcriber = transcriber(
                speech_api,
                self._transcription,
                smart_turn=True,
                listening_feedback=True,
                hesitation_ms=self.config.get("hesitation_seconds", 8) * 1000,
            )
        self.runtime = ResponseRuntime(
            host, answers, voice, bank, self._publish, self.config["audio_queue_chunks"]
        )
        self.speakers = None
        if speaker_api is not None:
            from xupon.features.people.identification import SpeakerWorker

            self.speakers = SpeakerWorker(speaker_api, self._publish)
        from xupon.features.people.registration import Interview
        from xupon.features.people.sqlite_store import installed_people
        from xupon.storage.database import current

        self.interview = Interview(
            store=installed_people() if current() else None,
            project=getattr(answers, "project", None),
            structured=getattr(answers, "structured_reply", None),
        )
        self.transcriber.audio_ready = lambda i, pcm: self.interview.capture(
            i, pcm, self.speakers.start if self.speakers else None
        )
        self.routed = getattr(answers, "uses_intent_router", False) is True
        if self.routed:
            self.memory.on_expire = getattr(answers, "reset_routing_context", None)
        self.answers_enabled = answers is not None
        self.voice_enabled = voice is not None
        self.stopped = False
        self._context_event()

    @property
    def history(self) -> list[dict[str, str]]:
        """Return the current memory records in chronological order."""
        return self.memory.records

    def _context_event(self) -> None:
        """Publish a context update only when its visible state has changed."""
        self.memory.expire()
        remaining = self.memory.remaining_seconds
        state = (
            self.memory.session_id,
            math.ceil(remaining / 60),
            len(self.history),
            self.memory.issue,
        )
        if state != self.last_context:
            self.last_context = state
            self.emit(
                "context",
                session_id=self.memory.session_id,
                remaining_seconds=remaining,
                turns=len(self.history),
                active=remaining > 0,
                message=self.memory.issue,
            )

    def _publish(self, event: str, **raw_fields: object) -> None:
        """Queue background events for ordered delivery by the capture loop."""
        fields = turn_fields(raw_fields)
        if event == "speaker" and fields.get("id") == self.id:
            self.speaker_state.update(
                phase=fields.get("phase", "idle"),
                speaker_id=fields.get("speaker_id", ""),
            )
        # LLM deltas are bounded to 512 tokens and the worker polls continuously.
        try:
            self.results.put((event, fields), timeout=0.5)
        except queue.Full:
            self.runtime.cancel()

    @property
    def busy(self) -> bool:
        """Indicate whether the transcriber currently owns an utterance."""
        return self.transcriber.busy

    @property
    def suppress_wake(self) -> bool:
        """Suppress overlapping activations during capture or output that cannot support interruption."""
        return (
            self.busy
            or (bool(self.interview.step) and self.response_active)
            or (
                self.runtime.output.active_turn is not None
                and not self.host.supports_barge_in
            )
        )

    def _remember(self, interrupted: bool = False) -> None:
        """Persist only the active turn's answer and preserve interruption status."""
        if not self.question or self.memory_token is None or not self.answer.strip():
            return
        text = self.answer
        if interrupted or self.voice_cancelled:
            text += localized("pipeline.the_reply_was_interrupted_the_listener")
        if text:
            self.remembered = self.memory.update(
                self.memory_token, text, interrupted=interrupted or self.voice_cancelled
            )

    def wake(self, after_frame: int, trigger: str = "wake") -> bool:
        """Start a fresh turn after the numbered frame and cancel obsolete output."""
        if (
            self.stopped
            or self.host.waiting
            or (self.interview.step and self.response_active)
        ):
            return False
        self._begin_turn(trigger)
        return self.transcriber.start(self.id, after_frame)

    def _begin_turn(self, trigger: str) -> None:
        """Retire prior work and assign a new ID shared by voice and typed turns."""
        if self.response_active:
            self._remember(interrupted=True)
        self.runtime.cancel()
        if self.speakers:
            self.speakers.cancel()
        self.transcriber.close()
        if self.metrics:
            self.metrics.finish("interrupted")
        self._context_event()
        self.followup_deadline = None
        self.farewell_eligible = False
        self.id += 1
        self.typed = trigger == "text"
        self.speaker_state = {"phase": "idle", "speaker_id": ""}
        self.question = self.answer = ""
        self.memory_token = None
        self.remembered = self.response_active = False
        self.voice_cancelled = False
        self.accept_results = True
        self.rearm_pending = False
        self.last_voice_ms = 0
        self.metrics = Metrics(self.id, self.config["metrics_file"], self.clock)
        if self.interview.step == "read":
            self.interview.take = b""
        self.metrics.mark("text_received" if self.typed else "capture_started")
        self.emit("turn_started", id=self.id, trigger=trigger)
        self._window_event()

    _transcription = input_updates.apply_transcription
    submit_text = input_updates.submit_text
    reset_context = input_updates.reset_context

    def feed(self, sequence: int, pcm: bytes) -> None:
        """Advance capture in frame order and detect onset during the follow-up window."""
        self.sequence = sequence
        self.transcriber.feed(sequence, pcm)
        capture = self.transcriber.capture
        if (
            self.metrics is not None
            and capture is not None
            and capture.last_voice_ms > self.last_voice_ms
        ):
            self.last_voice_ms = capture.last_voice_ms
            self.metrics.mark("last_user_speech", replace=True)
        if (
            self.followup_deadline is not None
            and self.clock() >= self.followup_deadline
            and not self.onset.candidate_ms
        ):
            self._expire_followup()
        if self.followup_deadline is not None and self.onset.feed(pcm):
            self.wake(max(0, sequence - 4), trigger="followup")

    def _window_event(self) -> None:
        """Publish the remaining listening interval only when the visible value changes."""
        remaining = (
            max(0, math.ceil(self.followup_deadline - self.clock()))
            if self.followup_deadline
            else 0
        )
        if remaining != self.last_window:
            self.last_window = remaining
            self.emit("conversation", id=self.id, remaining_seconds=remaining)

    def _end_listening(self) -> None:
        """Disarm the follow-up window and reset speech-onset state."""
        # The wake-free continuation window has a separate deadline from conversation memory.
        self.followup_deadline = None
        self.farewell_eligible = False
        self.onset.reset()
        self._window_event()

    def _expire_followup(self) -> None:
        """Close an expired window and schedule a farewell if its turn remains eligible."""
        if (
            self.followup_deadline is None
            or self.clock() < self.followup_deadline
            or self.onset.candidate_ms
        ):
            return
        eligible = self.farewell_eligible
        kind = self.farewell_kind
        request_id = self.id
        self._end_listening()

        def valid() -> bool:
            """Suppress the farewell once a new request or listening window takes ownership."""
            return (
                self.id == request_id
                and self.followup_deadline is None
                and not self.busy
                and not self.response_active
                and not self.voice_cancelled
                and not self.stopped
                and self.accept_results
                and not self.host.waiting
            )

        if eligible and kind is not None and valid():
            self.runtime.farewell(request_id, valid, kind=kind)

    def poll(self) -> None:
        """Drain completed recognition and reply events, advance follow-ups and expire conversation context."""
        self.transcriber.poll()
        interview_prompt = self.interview.poll_interpretation()
        if interview_prompt is not None and self.metrics is not None:
            self.emit("registration", id=self.id, prompt=interview_prompt)
            self.runtime.start(
                Turn(self.id, "", [], self.metrics, local_reply=interview_prompt)
            )
        if self.speakers:
            self.speakers.poll()
        if self.rearm_pending:
            self.rearm_pending = False
            self.wake(self.sequence)
        for _ in range(512):
            try:
                event, fields = self.results.get_nowait()
            except queue.Empty:
                break
            if event == "_device_changed":
                # The capture loop also observes the generation to reset resampling.
                continue
            if not self.accept_results or fields.get("id", self.id) != self.id:
                continue
            if event in (
                "registration_started",
                "secret_required",
            ) and not self.memory.active_turn(self.memory_token):
                continue
            if event == "registration_started":
                self.emit("registration", id=self.id, prompt=self.interview.start())
                continue
            if event == "routed_reset":
                token = self.memory.restart_turn(
                    self.memory_token, fields["session_id"]
                )
                if token is not None:
                    self.memory_token = token
                    self._context_event()
                    self.emit("context_reset", session_id=self.memory.session_id)
                continue
            if event == "secret_required":
                self.interview.challenge_for(
                    fields["profile_id"], fields["call"], fields["session"]
                )
                self.emit(
                    "registration", id=self.id, prompt=fields["prompt"], verifying=True
                )
                continue
            if event == "_response_complete":
                self.response_active = False
                self._remember(interrupted=fields["outcome"] == "answer_error")
                if self.interview.step and fields["outcome"] == "done":
                    self.wake(self.sequence, trigger="followup")
                elif not self.typed and fields["outcome"] != "answer_error":
                    self.onset.reset()
                    self.followup_deadline = (
                        self.clock() + self.config["followup_seconds"]
                    )
                    self.farewell_kind = fields.get("farewell_kind", "answered")
                    self.farewell_eligible = (
                        self.voice_enabled
                        and fields["outcome"] == "done"
                        and self.farewell_kind in ("answered", "incomplete")
                    )
                else:
                    self._end_listening()
            else:
                if event == "research" and fields.get("phase") == "done":
                    self.memory.note_sources(
                        self.memory_token,
                        fields.get("sources"),
                        fields.get("diagnostic_tool_id"),
                    )
                if event == "answer":
                    self.answer = fields.get("text", self.answer)
                    if fields.get("phase") == "done":
                        self._remember()
                self.emit(event, **fields)
        if self.followup_deadline and self.clock() >= self.followup_deadline:
            if not self.onset.candidate_ms:
                self._expire_followup()
        self._window_event()
        self._context_event()

    def stop_voice(self) -> None:
        """Interrupt current speech and clear its follow-up eligibility."""
        self.voice_cancelled = True
        self.runtime.stop_voice()
        if self.response_active:
            self._remember(interrupted=True)

    def chime(self, request_id: int, reason: str) -> None:
        """Play a listening cue only while the matching capture is still open."""

        def valid() -> bool:
            """Check capture ownership again at playback time."""
            capture = self.transcriber.capture
            return request_id == self.id and capture is not None and not capture.done

        if not self.interview.step:
            self.runtime.chime(request_id, reason, valid)

    def input_lost(self) -> None:
        """Terminate incomplete capture and discard follow-up state after a device discontinuity."""
        if self.interview.step:
            self.interview.reset()
            self.emit("registration", id=self.id, prompt="")
        self.accept_results = False
        self.rearm_pending = False
        if self.metrics:
            self.metrics.finish("input_lost")
        self.runtime.cancel()
        if self.speakers:
            self.speakers.cancel()
            self.emit("speaker", id=self.id, phase="idle", speaker_id="", message="")
        if self.response_active:
            self._remember(interrupted=True)
            self.emit(
                "answer",
                id=self.id,
                phase="error",
                text=self.answer,
                message=localized(
                    "pipeline.audio_device_changed_interrupting_the_reply"
                ),
            )
        self.response_active = False
        self.transcriber.input_lost()
        self._end_listening()
        self.emit("voice", id=self.id, phase="cancelled")

    def close(self) -> None:
        """Release capture, output, identification and memory resources owned by the conversation."""
        if self.stopped:
            return
        self.stopped = True
        # Persist the final history even if audio or the network fails.
        with ExitStack() as cleanup:
            close_api = getattr(self.transcriber.api, "close", None)
            if close_api:
                cleanup.callback(close_api)
            cleanup.callback(self.memory.close)
            cleanup.callback(self.runtime.close)
            if self.speakers:
                cleanup.callback(self.speakers.close)
            cleanup.callback(self.transcriber.shutdown)
            if self.response_active:
                self._remember(interrupted=True)
