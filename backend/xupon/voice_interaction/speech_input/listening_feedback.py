"""Publish elapsed capture time and rate-limited listening cues."""

from __future__ import annotations

from typing import TYPE_CHECKING

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.command import SILENCE_MS

if TYPE_CHECKING:
    from xupon.voice_interaction.speech_input.transcription import CommandTranscriber

STREAM_IDLE_S = 2.0
BEEP_INTERVAL_S = 3.5
ATTENTION_DELAY_MS = 2500
ATTENTION_INTERVAL_S = 2.5


def progress(self: CommandTranscriber) -> None:
    """Publish current capture duration and confirmed voice progress."""
    if self.capture is None:
        return
    message = self.turn_detector_issue
    if self.progress_warned:
        message = localized("transcription.transcription_is_taking_longer_than_usual")
    if (
        self.listening_feedback
        and self._thinking()
        and self.capture.silence_ms >= ATTENTION_DELAY_MS
    ):
        remaining = max(0, (self.hesitation_ms - self.capture.silence_ms + 999) // 1000)
        message = localized(
            "transcription.take_your_time_waiting_s", remaining=remaining
        )
    self.emit(
        "transcription",
        id=self.request_id,
        phase="capturing",
        text=self.text,
        elapsed_ms=self.capture.elapsed_ms,
        silence_ms=self.capture.silence_ms,
        message=message,
    )


def maybe_beep(self: CommandTranscriber) -> None:
    """Rate-limit listening feedback across activations using the shared monotonic clock."""
    if self.capture is None or self.capture.done:
        return
    now = self.clock()
    if self.listening_feedback:
        # The prompt keeps listening active and leaves the reply and STT commit pending.
        if (
            self._thinking()
            and self.capture.silence_ms >= ATTENTION_DELAY_MS
            and not self.capture.candidate_ms
            and (self.last_beep is None or now >= self.last_beep + ATTENTION_INTERVAL_S)
        ):
            self.last_beep = now
            self.emit(
                "listening_feedback",
                id=self.request_id,
                reason=localized("transcription.waiting_for_you_to_finish_still"),
                revision=self.capture.voice_revision,
            )
        return
    silence_half = SILENCE_MS / 2 <= self.capture.silence_ms < SILENCE_MS
    text_half = (
        self.progress_deadline is not None
        and self.progress_deadline - self.progress_window_s / 2
        <= now
        < self.progress_deadline
    )
    if (silence_half or text_half) and (
        self.last_beep is None or now >= self.last_beep + BEEP_INTERVAL_S
    ):
        self.last_beep = now
        silence_ms = self.capture.silence_ms
        text_ms = (
            round((self.progress_window_s - (self.progress_deadline - now)) * 1000)
            if text_half and self.progress_deadline is not None
            else 0
        )
        if silence_half and text_half:
            reason = localized(
                "transcription.no_speech_or_text_ms",
                silence_ms=silence_ms,
                text_ms=text_ms,
            )
        elif silence_half:
            reason = localized("transcription.silence_ms", silence_ms=silence_ms)
        else:
            reason = localized("transcription.no_new_text_ms", text_ms=text_ms)
        self.emit("waiting_beep", id=self.request_id, reason=reason)


def text_progress(self: CommandTranscriber, initial: bool = False) -> None:
    """Start the text-progress clock, allowing provider-specific startup latency."""
    self.progress_started = self.clock()
    self.progress_window_s = STREAM_IDLE_S
    if initial and not self.smart_turn:
        # Scribe collects about two seconds of audio before its first partial. In legacy mode
        # start the two-second update clock after that result and preserve the local silence
        # endpoint.
        self.progress_window_s = max(
            STREAM_IDLE_S,
            getattr(self.api, "initial_text_timeout_s", STREAM_IDLE_S),
        )
    self.progress_deadline = self.progress_started + self.progress_window_s
    self.progress_warned = False
