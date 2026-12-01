"""Capture audio after activation and coordinate partial and final transcripts."""

from __future__ import annotations

import queue
import re
import time
from collections import deque
from collections.abc import Callable

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.command import (
    CONFIRM_MS as CONFIRM_MS,
    INITIAL_SPEECH_MS as INITIAL_SPEECH_MS,
    MAX_COMMAND_MS as MAX_COMMAND_MS,
    SAMPLE_RATE as SAMPLE_RATE,
    SILENCE_MS as SILENCE_MS,
    VAD_FRAME_BYTES as VAD_FRAME_BYTES,
    VAD_FRAME_MS as VAD_FRAME_MS,
    CommandCapture as CommandCapture,
)
from xupon.voice_interaction.capture.ports import ProbabilityModel
from xupon.voice_interaction.capture.silero import SileroVad as SileroVad
from xupon.voice_interaction.capture.smart_turn import TurnDetectorWorker, TurnToken
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_input.endpointing import (
    SMART_SILENCE_MAX_MS as SMART_SILENCE_MAX_MS,
    SMART_SILENCE_MIN_MS as SMART_SILENCE_MIN_MS,
    check_turn,
    silence_limit,
    thinking,
    unfinished_thought as unfinished_thought,
)
from xupon.voice_interaction.speech_input.listening_feedback import (
    ATTENTION_DELAY_MS as ATTENTION_DELAY_MS,
    ATTENTION_INTERVAL_S as ATTENTION_INTERVAL_S,
    BEEP_INTERVAL_S as BEEP_INTERVAL_S,
    STREAM_IDLE_S as STREAM_IDLE_S,
    maybe_beep,
    progress,
    text_progress,
)
from xupon.voice_interaction.speech_input.ports import (
    RecognitionEvent,
    RecognitionStream,
    SpeechRecognizer,
)

SPEECH_PREROLL_MS = 320
FINAL_TIMEOUT_S = 10
STREAM_STALL_S = 10.0


class CommandTranscriber:
    """Coordinate one utterance and publish its events from the capture thread."""

    _check_turn = check_turn
    _silence_limit = silence_limit
    _thinking = thinking
    _maybe_beep = maybe_beep
    _progress = progress
    _text_progress = text_progress

    def __init__(
        self,
        api: SpeechRecognizer,
        emit: EventPublisher,
        capture_factory: Callable[[], CommandCapture] | None = None,
        clock: Callable[[], float] = time.monotonic,
        smart_turn: bool = False,
        turn_detector: ProbabilityModel | None = None,
        audio_ready: Callable[[int, bytes], None] | None = None,
        listening_feedback: bool = False,
        hesitation_ms: int = 8000,
    ) -> None:
        """Set up preroll, recognition and optional endpoint inference. Fall back to silence detection if the model fails."""
        self.api, self.emit, self.clock = api, emit, clock
        self.audio_ready = audio_ready
        self.audio_sent = False
        self.smart_turn = smart_turn
        self.provides_partials: bool = getattr(api, "provides_partials", True)
        self.listening_feedback = listening_feedback
        self.hesitation_ms = hesitation_ms
        self.turn_incomplete = False
        self.turn_detector: TurnDetectorWorker[TurnToken] | None = None
        self.turn_detector_issue = ""
        self.endpoint_metrics: list[dict[str, object]] = []
        if smart_turn:
            from xupon.voice_interaction.capture.smart_turn import SmartTurn

            try:
                self.turn_detector = TurnDetectorWorker(
                    turn_detector if turn_detector is not None else SmartTurn()
                )
            except Exception as error:
                self.turn_detector_issue = (
                    str(error)
                    if isinstance(error, RuntimeError)
                    else localized("transcription.smart_turn_is_unavailable_using_one")
                )
            # An earlier configuration must not close the RPC in the middle of this pause.
            if hasattr(self.api, "smart_turn"):
                self.api.smart_turn = True
        if capture_factory is None:
            vad = SileroVad()

            def new_capture() -> CommandCapture:
                """Keep the shared voice detector across captures."""
                return CommandCapture(vad)

            capture_factory = new_capture
        self.capture_factory: Callable[[], CommandCapture] = capture_factory
        self.history: deque[tuple[int, bytes]] = deque(maxlen=50)
        self.capture: CommandCapture | None = None
        self.stream: RecognitionStream | None = None
        self.request_id: int | None = None
        self.results: queue.Queue[tuple[int, RecognitionEvent]] = queue.Queue()
        self.last_sequence = 0
        self.text = ""
        self.deadline: float | None = None
        self.words: tuple[str, ...] = ()
        self.progress_deadline: float | None = None
        self.last_beep: float | None = (
            None  # Both prompts share this state across activations.
        )
        self.progress_started: float | None = None
        self.progress_warned = False
        self.progress_window_s = STREAM_IDLE_S
        self.turn_epoch = 0
        self.pending_turn_token: TurnToken | None = None
        self.last_turn_check_ms: int | None = None
        self.last_voice_revision: int | None = None

    @property
    def busy(self) -> bool:
        """Indicate whether a request owns the capture and recognition state."""
        return self.request_id is not None

    def start(self, request_id: int, after_frame: int) -> bool:
        """Open a command after a numbered frame and replay retained audio. Reject busy or expired requests."""
        if self.busy:
            return False
        if after_frame > self.last_sequence or (
            self.history and after_frame < self.history[0][0] - 1
        ):
            self.emit(
                "transcription",
                id=request_id,
                phase="error",
                message=localized("transcription.activation_arrived_too_late_say_the"),
            )
            return False
        self.capture = self.capture_factory()
        if self.smart_turn:
            self.capture.silence_limit_ms = (
                SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS
            )
        self.turn_epoch += 1
        if self.turn_detector:
            self.turn_detector.reset()
        self.pending_turn_token = self.last_turn_check_ms = self.last_voice_revision = (
            None
        )
        self.endpoint_metrics = []
        self.request_id, self.text, self.deadline = request_id, "", None
        self.turn_incomplete = False
        self.provides_partials = getattr(self.api, "provides_partials", True)
        self.audio_sent = False
        self.words, self.progress_deadline = (), None
        self.progress_started, self.progress_warned = None, False
        self._progress()
        for sequence, pcm in self.history:
            if (
                sequence > after_frame
                and self.capture is not None
                and not self.capture.done
            ):
                self._feed_capture(pcm)
        return True

    def feed(self, sequence: int, pcm: bytes) -> None:
        """Keep sequence-tagged preroll and forward each new frame to the active capture."""
        self.last_sequence = sequence
        self.history.append((sequence, pcm))
        if self.capture is not None and not self.capture.done:
            self._feed_capture(pcm)

    def _feed_capture(self, pcm: bytes) -> None:
        """Forward accepted PCM to the recognizer and finalize when the local endpoint fires."""
        if self.capture is None:
            return
        self._silence_limit()
        accepted = self.capture.feed(pcm)
        if (
            self.listening_feedback
            and self.capture.reason == "silence"
            and self._thinking()
        ):
            self.capture.reason = "hesitation"
        self._check_turn()
        try:
            if self.stream is None and self.capture.has_voice:
                request_id = self.request_id
                assert (
                    request_id is not None and self.capture.first_voice_ms is not None
                )
                self.stream = self.api.open_stream(
                    lambda result: self.results.put((request_id, result))
                )
                # Send a short onset margin with the first phonemes. The four-second network queue
                # cannot hold the entire initial wait.
                start_ms = max(0, self.capture.first_voice_ms - SPEECH_PREROLL_MS)
                start_byte = start_ms * SAMPLE_RATE * 2 // 1000
                self.stream.send(bytes(self.capture.audio[start_byte:]))
            elif self.stream is not None:
                self.stream.send(accepted)
        except Exception as error:
            self._complete("error", message=str(error))
            return
        if self.capture.done:
            self._finish_capture()
        else:
            self._progress()
            self._maybe_beep()

    def _finish_capture(self) -> None:
        """Finish the recognizer and arm its final-result deadline after local capture stops."""
        if self.capture is None:
            return
        self.progress_deadline = None
        self._publish_audio()
        if self.stream is None:
            self._complete(
                "done",
                message=localized("transcription.no_speech_detected_after_activation"),
            )
            return
        self.stream.finish()
        self.deadline = self.clock() + getattr(
            self.api, "final_timeout_s", FINAL_TIMEOUT_S
        )
        reasons = {
            "limit": localized("transcription.the_30_s_limit_was_reached"),
            "words": localized(
                "transcription.no_new_text_for_s_finalizing",
                progress_window_s=self.progress_window_s,
            ),
            "semantic": localized(
                "transcription.end_of_speech_confirmed_finalizing_the"
            ),
            "hesitation": localized(
                "transcription.long_pause_detected_waiting_for_clarification"
            ),
        }
        self.emit(
            "transcription",
            id=self.request_id,
            phase="transcribing",
            text=self.text,
            elapsed_ms=self.capture.elapsed_ms,
            silence_ms=self.capture.silence_ms,
            message=reasons.get(
                self.capture.reason,
                localized("transcription.finalizing_the_transcript"),
            ),
        )

    def _complete(self, phase: str, text: str = "", message: str = "") -> None:
        """Publish one terminal transcription event with endpoint metrics and release the turn."""
        if phase == "done":
            self._publish_audio()
        self.emit(
            "transcription",
            id=self.request_id,
            phase=phase,
            text=text,
            message=message,
            endpoint_reason=self.capture.reason if self.capture else "",
            endpoint_metrics=self.endpoint_metrics,
        )
        self.close()

    def _publish_audio(self) -> None:
        """Deliver the voiced portion once to speaker identification and isolate callback failures."""
        capture = self.capture
        if (
            self.audio_ready is None
            or self.audio_sent
            or capture is None
            or not capture.has_voice
        ):
            return
        self.audio_sent = True
        assert self.request_id is not None and capture.first_voice_ms is not None
        start_ms = max(0, capture.first_voice_ms - SPEECH_PREROLL_MS)
        end_ms = min(capture.elapsed_ms, capture.last_voice_ms + 160)
        pcm = bytes(
            capture.audio[
                start_ms * SAMPLE_RATE * 2 // 1000 : end_ms * SAMPLE_RATE * 2 // 1000
            ]
        )
        try:
            self.audio_ready(self.request_id, pcm)
        except Exception:
            # Identification is informational. A failure must leave capture and STT running.
            self.emit(
                "speaker",
                id=self.request_id,
                phase="error",
                speaker_id="",
                message=localized(
                    "transcription.unable_to_start_speaker_identification"
                ),
            )

    def close(self) -> None:
        """Cancel the current stream and invalidate queued endpoint work."""
        if self.stream is not None:
            self.stream.cancel()
        self.capture = self.stream = self.request_id = self.deadline = None
        self.progress_deadline = None
        self.progress_started = None
        self.pending_turn_token = None
        if self.turn_detector:
            self.turn_detector.reset()

    def shutdown(self) -> None:
        """Close the current turn and stop the local inference worker."""
        self.close()
        if self.turn_detector:
            self.turn_detector.close()

    def input_lost(self) -> None:
        """Clear preroll and terminate any active command at a capture discontinuity."""
        # Keep phonemes on opposite sides of a reconnect separate to avoid submitting a truncated
        # command.
        self.history.clear()
        if self.busy:
            self._complete(
                "error",
                message=localized(
                    "transcription.the_microphone_disconnected_during_the_command"
                ),
            )

    def poll(self) -> None:
        """Drain recognition events for the active request and enforce speech and final-result deadlines."""
        while True:
            try:
                request_id, result = self.results.get_nowait()
            except queue.Empty:
                break
            if request_id != self.request_id or self.capture is None:
                continue
            kind = result["kind"]
            if kind == "retrying":
                self.text, self.words = "", ()
                self.progress_started = self.progress_deadline = None
                self.provides_partials = result.get("provides_partials", True)
                self.progress_warned = False
                if not self.capture.done:
                    self._progress()
            elif kind == "streaming":
                if not self.capture.done and self.progress_deadline is None:
                    # Start the window after login and connection setup complete.
                    self._text_progress(initial=True)
            elif kind == "partial":
                self.text = result["text"]
                if not self.capture.done:
                    words = tuple(re.findall(r"\w+", self.text.casefold()))
                    # Repeated text, empty updates, punctuation and timestamps do not extend the
                    # progress window.
                    if words and words != self.words:
                        self.words = words
                        self._text_progress()
                    self._silence_limit()
                    self._progress()
            elif kind == "endpoint":
                if not self.capture.done and not self.smart_turn:
                    self.capture.stop("cloud")
                    self._finish_capture()
            elif kind == "done":
                if self.smart_turn and not self.capture.done:
                    self._complete(
                        "error",
                        message=localized(
                            "transcription.transcription_ended_before_the_end_of"
                        ),
                    )
                    continue
                text = result["text"]
                self._complete(
                    "done",
                    text=text,
                    message=""
                    if text
                    else localized("transcription.no_text_was_recognized_in_this"),
                )
            elif kind == "error":
                self._complete("error", message=result["message"])
        if self.capture is not None and not self.capture.done:
            self._check_turn()
            if self.capture.done:
                self._finish_capture()
        if (
            self.capture is not None
            and not self.capture.done
            and self.progress_deadline is not None
            and self.clock() >= self.progress_deadline
        ):
            if self.smart_turn:
                if (
                    self.progress_started is not None
                    and self.clock() >= self.progress_started + STREAM_STALL_S
                    and not (
                        self.listening_feedback
                        and self._thinking()
                        and self.capture.silence_ms >= 1000
                    )
                ):
                    reason = localized(
                        "transcription.transcription_stalled_for_10_seconds_try"
                    )
                    if callable(stalled := getattr(self.stream, "stalled", None)):
                        self.progress_deadline = None
                        stalled(reason)
                    else:
                        self._complete("error", message=reason)
                elif not self.progress_warned:
                    self.progress_warned = True
                    self._progress()
            else:
                # Preserve the behavior of the selectable legacy pipeline.
                self.capture.stop("words")
                self._finish_capture()
        if self.deadline is not None and self.clock() >= self.deadline:
            self._complete(
                "error",
                message=localized(
                    "transcription.transcription_timed_out_while_finishing_try"
                ),
            )
        self._maybe_beep()
