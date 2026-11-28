"""Capture audio after activation and coordinate partial and final transcripts."""

from __future__ import annotations

import queue
import re
import time
import unicodedata
from collections import deque
from collections.abc import Callable

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.command import (
    CONFIRM_MS as CONFIRM_MS, INITIAL_SPEECH_MS as INITIAL_SPEECH_MS, MAX_COMMAND_MS as MAX_COMMAND_MS,
    SAMPLE_RATE as SAMPLE_RATE, SILENCE_MS as SILENCE_MS, VAD_FRAME_BYTES as VAD_FRAME_BYTES,
    VAD_FRAME_MS as VAD_FRAME_MS, CommandCapture as CommandCapture,
)
from xupon.voice_interaction.capture.ports import ProbabilityModel
from xupon.voice_interaction.capture.silero import SileroVad as SileroVad
from xupon.voice_interaction.capture.smart_turn import TurnDetectorWorker, TurnToken
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_input.ports import RecognitionEvent, RecognitionStream, SpeechRecognizer

SPEECH_PREROLL_MS = 320
STREAM_IDLE_S = 2.0
BEEP_INTERVAL_S = 3.5
ATTENTION_DELAY_MS = 2500
ATTENTION_INTERVAL_S = 2.5
FINAL_TIMEOUT_S = 10
SMART_SILENCE_MIN_MS = 500
SMART_SILENCE_MAX_MS = 2_500
STREAM_STALL_S = 10.0


def unfinished_thought(text: str) -> bool:
    """Recognize a trailing hesitation that warrants a longer local silence window."""
    text = "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(c))
    words = re.findall(r"\w+", text)
    if words[:1] == ["xupon"]:
        words = words[1:]
    if not words:
        return False
    if all(word in {"um", "uh", "hmm", "erm"} for word in words):
        return True
    if words[-1] in {"the", "with", "because", "about", "but"} or " ".join(words) in {
            "let me think", "i was wondering", "i just wanted to", "i have a question about"}:
        return True
    if all(word in {"eh", "e", "hum", "hmm", "ahn", "ah", "uh", "tipo"} for word in words):
        return True
    if words[-1] in {"em", "com", "de", "do", "da", "dos", "das", "sobre", "para", "pra", "por", "se", "mas",
                     "uma", "um", "o", "a", "os", "as", "eh", "ahn", "hmm", "hum"}:
        return True
    if words[-1] in {"e", "que", "porque"} and not text.rstrip().endswith("?"):
        return True
    phrase = " ".join(word for index, word in enumerate(words) if index == 0 or word != words[index - 1])
    return phrase in {"tenho uma duvida", "estou com uma duvida", "to com uma duvida",
                      "uma duvida", "com uma duvida", "eu queria", "eu quero", "queria saber", "eu queria saber",
                      "deixa eu pensar", "deixe eu pensar", "como e que"}


class CommandTranscriber:
    """Coordinate one utterance and publish its events from the capture thread."""

    def __init__(
        self, api: SpeechRecognizer, emit: EventPublisher,
        capture_factory: Callable[[], CommandCapture] | None = None,
        clock: Callable[[], float] = time.monotonic, smart_turn: bool = False,
        turn_detector: ProbabilityModel | None = None,
        audio_ready: Callable[[int, bytes], None] | None = None, listening_feedback: bool = False,
        hesitation_ms: int = 8000,
    ) -> None:
        """Set up preroll, recognition and optional endpoint inference. Fall back to silence detection if the model fails."""
        self.api, self.emit, self.clock = api, emit, clock
        self.audio_ready = audio_ready
        self.audio_sent = False
        self.smart_turn = smart_turn
        self.listening_feedback = listening_feedback
        self.hesitation_ms = hesitation_ms
        self.turn_incomplete = False
        self.turn_detector: TurnDetectorWorker[TurnToken] | None = None
        self.turn_detector_issue = ""
        self.endpoint_metrics: list[dict[str, object]] = []
        if smart_turn:
            from xupon.voice_interaction.capture.smart_turn import SmartTurn
            try:
                self.turn_detector = TurnDetectorWorker(turn_detector if turn_detector is not None else SmartTurn())
            except Exception as error:
                self.turn_detector_issue = (str(error) if isinstance(error, RuntimeError) else
                                            localized("transcription.smart_turn_is_unavailable_using_one"))
            # An earlier configuration must not close the RPC in the middle of this pause.
            if hasattr(self.api, "smart_turn"):
                self.api.smart_turn = True
        if capture_factory is None:
            vad = SileroVad()
            capture_factory = lambda: CommandCapture(vad)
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
        self.last_beep: float | None = None  # Both prompts share this state across activations.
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
        if after_frame > self.last_sequence or (self.history and after_frame < self.history[0][0] - 1):
            self.emit("transcription", id=request_id, phase="error",
                      message=localized("transcription.activation_arrived_too_late_say_the"))
            return False
        self.capture = self.capture_factory()
        if self.smart_turn:
            self.capture.silence_limit_ms = SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS
        self.turn_epoch += 1
        if self.turn_detector:
            self.turn_detector.reset()
        self.pending_turn_token = self.last_turn_check_ms = self.last_voice_revision = None
        self.endpoint_metrics = []
        self.request_id, self.text, self.deadline = request_id, "", None
        self.turn_incomplete = False
        self.audio_sent = False
        self.words, self.progress_deadline = (), None
        self.progress_started, self.progress_warned = None, False
        self._progress()
        for sequence, pcm in self.history:
            if sequence > after_frame and self.capture is not None and not self.capture.done:
                self._feed_capture(pcm)
        return True

    def feed(self, sequence: int, pcm: bytes) -> None:
        """Keep sequence-tagged preroll and forward each new frame to the active capture."""
        self.last_sequence = sequence
        self.history.append((sequence, pcm))
        if self.capture is not None and not self.capture.done:
            self._feed_capture(pcm)

    def _progress(self) -> None:
        """Publish current capture duration and confirmed voice progress."""
        if self.capture is None:
            return
        message = self.turn_detector_issue
        if self.progress_warned:
            message = localized("transcription.transcription_is_taking_longer_than_usual")
        if self.listening_feedback and self._thinking() and self.capture.silence_ms >= ATTENTION_DELAY_MS:
            remaining = max(0, (self.hesitation_ms - self.capture.silence_ms + 999) // 1000)
            message = localized("transcription.take_your_time_waiting_s", remaining=remaining)
        self.emit("transcription", id=self.request_id, phase="capturing", text=self.text,
                  elapsed_ms=self.capture.elapsed_ms, silence_ms=self.capture.silence_ms,
                  message=message)

    def _maybe_beep(self) -> None:
        """Rate-limit listening feedback across activations using the shared monotonic clock."""
        if self.capture is None or self.capture.done:
            return
        now = self.clock()
        if self.listening_feedback:
            # The prompt keeps listening active and leaves the reply and STT commit pending.
            if (self._thinking() and self.capture.silence_ms >= ATTENTION_DELAY_MS
                    and not self.capture.candidate_ms
                    and (self.last_beep is None or now >= self.last_beep + ATTENTION_INTERVAL_S)):
                self.last_beep = now
                self.emit("listening_feedback", id=self.request_id,
                          reason=localized("transcription.waiting_for_you_to_finish_still"),
                          revision=self.capture.voice_revision)
            return
        silence_half = SILENCE_MS / 2 <= self.capture.silence_ms < SILENCE_MS
        text_half = (self.progress_deadline is not None
                     and self.progress_deadline - self.progress_window_s / 2 <= now < self.progress_deadline)
        if ((silence_half or text_half)
                and (self.last_beep is None or now >= self.last_beep + BEEP_INTERVAL_S)):
            self.last_beep = now
            silence_ms = self.capture.silence_ms
            text_ms = round((self.progress_window_s - (self.progress_deadline - now)) * 1000) if text_half and self.progress_deadline is not None else 0
            if silence_half and text_half:
                reason = localized("transcription.no_speech_or_text_ms", silence_ms=silence_ms, text_ms=text_ms)
            elif silence_half:
                reason = localized("transcription.silence_ms", silence_ms=silence_ms)
            else:
                reason = localized("transcription.no_new_text_ms", text_ms=text_ms)
            self.emit("waiting_beep", id=self.request_id, reason=reason)

    def _thinking(self) -> bool:
        """Combine unfinished transcript evidence with the local turn detector."""
        return unfinished_thought(self.text) or self.turn_incomplete

    def _silence_limit(self) -> None:
        """Adapt the endpoint timeout to hesitation and local detector availability."""
        if self.capture is None:
            return
        if not self.listening_feedback:
            return
        if self._thinking():
            self.capture.silence_limit_ms = self.hesitation_ms
        elif not self.words:
            # The first Scribe partial can arrive after the first pause.
            self.capture.silence_limit_ms = INITIAL_SPEECH_MS
        else:
            self.capture.silence_limit_ms = SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS

    def _feed_capture(self, pcm: bytes) -> None:
        """Forward accepted PCM to the recognizer and finalize when the local endpoint fires."""
        if self.capture is None:
            return
        self._silence_limit()
        accepted = self.capture.feed(pcm)
        if self.listening_feedback and self.capture.reason == "silence" and self._thinking():
            self.capture.reason = "hesitation"
        self._check_turn()
        try:
            if self.stream is None and self.capture.has_voice:
                request_id = self.request_id
                assert request_id is not None and self.capture.first_voice_ms is not None
                self.stream = self.api.open_stream(lambda result: self.results.put((request_id, result)))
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
            self._complete("done", message=localized("transcription.no_speech_detected_after_activation"))
            return
        self.stream.finish()
        self.deadline = self.clock() + FINAL_TIMEOUT_S
        reasons = {
            "limit": localized("transcription.the_30_s_limit_was_reached"),
            "words": localized("transcription.no_new_text_for_s_finalizing", progress_window_s=self.progress_window_s),
            "semantic": localized("transcription.end_of_speech_confirmed_finalizing_the"),
            "hesitation": localized("transcription.long_pause_detected_waiting_for_clarification"),
        }
        self.emit("transcription", id=self.request_id, phase="transcribing", text=self.text,
                  elapsed_ms=self.capture.elapsed_ms, silence_ms=self.capture.silence_ms,
                  message=reasons.get(self.capture.reason, localized("transcription.finalizing_the_transcript")))

    def _complete(self, phase: str, text: str = "", message: str = "") -> None:
        """Publish one terminal transcription event with endpoint metrics and release the turn."""
        if phase == "done":
            self._publish_audio()
        self.emit("transcription", id=self.request_id, phase=phase, text=text, message=message,
                  endpoint_reason=self.capture.reason if self.capture else "",
                  endpoint_metrics=self.endpoint_metrics)
        self.close()

    def _publish_audio(self) -> None:
        """Deliver the voiced portion once to speaker identification and isolate callback failures."""
        capture = self.capture
        if self.audio_ready is None or self.audio_sent or capture is None or not capture.has_voice:
            return
        self.audio_sent = True
        assert self.request_id is not None and capture.first_voice_ms is not None
        start_ms = max(0, capture.first_voice_ms - SPEECH_PREROLL_MS)
        end_ms = min(capture.elapsed_ms, capture.last_voice_ms + 160)
        pcm = bytes(capture.audio[start_ms * SAMPLE_RATE * 2 // 1000:
                                  end_ms * SAMPLE_RATE * 2 // 1000])
        try:
            self.audio_ready(self.request_id, pcm)
        except Exception:
            # Identification is informational. A failure must leave capture and STT running.
            self.emit("speaker", id=self.request_id, phase="error", speaker_id="",
                      message=localized("transcription.unable_to_start_speaker_identification"))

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

    def _check_turn(self) -> None:
        """Apply only results for the current speech revision and submit new eligible audio tails."""
        capture = self.capture
        if self.turn_detector is None or capture is None or capture.done:
            return
        revision = capture.voice_revision
        if revision != self.last_voice_revision:
            self.turn_detector.reset()
            self.last_voice_revision = revision
            self.pending_turn_token = self.last_turn_check_ms = None
            self.turn_incomplete = False
        result = self.turn_detector.poll()
        if result is not None and result["token"] == self.pending_turn_token:
            self.pending_turn_token = None
            self.endpoint_metrics.append({"elapsed_ms": capture.elapsed_ms,
                                          "silence_ms": capture.silence_ms,
                                          "probability": result["probability"],
                                          "duration_ms": result["duration_ms"],
                                          "error": result["error"]})
            if result["error"]:
                self.turn_detector_issue = result["error"]
                self.turn_detector.close(wait=False)
                self.turn_detector = None
                capture.silence_limit_ms = SILENCE_MS
                self._silence_limit()
                if capture.silence_ms >= capture.silence_limit_ms and not capture.candidate_ms:
                    capture.stop("silence")
            elif result["probability"] is None:
                return
            elif self.listening_feedback and (unfinished_thought(self.text) or not self.words
                                               or result["probability"] <= 0.5):
                self.turn_incomplete = result["probability"] <= 0.5
                self._silence_limit()
            elif (result["probability"] > 0.5 and capture.has_voice
                  and capture.silence_ms >= SMART_SILENCE_MIN_MS and not capture.candidate_ms):
                capture.stop("semantic")
        if (self.turn_detector is not None and not capture.done and capture.has_voice
                and not capture.candidate_ms and capture.silence_ms >= SMART_SILENCE_MIN_MS
                and self.pending_turn_token is None
                and (self.last_turn_check_ms is None
                     or capture.processed_ms - self.last_turn_check_ms >= SMART_SILENCE_MIN_MS)):
            self.last_turn_check_ms = capture.processed_ms
            self.pending_turn_token = (self.turn_epoch, revision, capture.processed_ms)
            self.turn_detector.submit(self.pending_turn_token, capture.audio)

    def _text_progress(self, initial: bool = False) -> None:
        """Start the text-progress clock, allowing provider-specific startup latency."""
        self.progress_started = self.clock()
        self.progress_window_s = STREAM_IDLE_S
        if initial and not self.smart_turn:
            # Scribe collects about two seconds of audio before its first partial. In legacy mode
            # start the two-second update clock after that result and preserve the local silence
            # endpoint.
            self.progress_window_s = max(STREAM_IDLE_S, getattr(self.api, "initial_text_timeout_s", STREAM_IDLE_S))
        self.progress_deadline = self.progress_started + self.progress_window_s
        self.progress_warned = False

    def input_lost(self) -> None:
        """Clear preroll and terminate any active command at a capture discontinuity."""
        # Keep phonemes on opposite sides of a reconnect separate to avoid submitting a truncated
        # command.
        self.history.clear()
        if self.busy:
            self._complete("error", message=localized("transcription.the_microphone_disconnected_during_the_command"))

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
            if kind == "streaming":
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
                    self._complete("error", message=localized("transcription.transcription_ended_before_the_end_of"))
                    continue
                text = result["text"]
                self._complete("done", text=text,
                               message="" if text else localized("transcription.no_text_was_recognized_in_this"))
            elif kind == "error":
                self._complete("error", message=result["message"])
        if self.capture is not None and not self.capture.done:
            self._check_turn()
            if self.capture.done:
                self._finish_capture()
        if (self.capture is not None and not self.capture.done
                and self.progress_deadline is not None and self.clock() >= self.progress_deadline):
            if self.smart_turn:
                if (self.progress_started is not None and self.clock() >= self.progress_started + STREAM_STALL_S
                        and not (self.listening_feedback and self._thinking()
                                 and self.capture.silence_ms >= 1000)):
                    self._complete("error", message=localized("transcription.transcription_stalled_for_10_seconds_try"))
                elif not self.progress_warned:
                    self.progress_warned = True
                    self._progress()
            else:
                # Preserve the behavior of the selectable legacy pipeline.
                self.capture.stop("words")
                self._finish_capture()
        if self.deadline is not None and self.clock() >= self.deadline:
            self._complete("error", message=localized("transcription.transcription_timed_out_while_finishing_try"))
        self._maybe_beep()
