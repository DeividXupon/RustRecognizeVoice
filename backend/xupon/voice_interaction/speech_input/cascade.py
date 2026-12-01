"""Replay one bounded utterance to ordered recognizers after transport errors."""

import threading
import time
from collections.abc import Callable, Mapping
from contextvars import copy_context

from xupon.provider_chain import ProviderChain
from xupon.bootstrap.regional import message
from xupon.storage.telemetry import active, in_turn
from xupon.voice_interaction.capture.command import MAX_COMMAND_MS, SAMPLE_RATE
from xupon.voice_interaction.speech_input.ports import (
    RecognitionEvent,
    RecognitionStream,
    SpeechRecognizer,
)
from xupon.voice_interaction.speech_input.transcription import FINAL_TIMEOUT_S

MAX_BYTES = SAMPLE_RATE * 2 * MAX_COMMAND_MS // 1000
CHUNK_BYTES = 2560
FINAL_ONLY = {"uncloseai", "groq"}


class RecognitionCascade(ProviderChain[SpeechRecognizer]):
    """Own lazily initialized clients and isolate each utterance and its callbacks."""

    def __init__(
        self, factories: Mapping[str, Callable[[], SpeechRecognizer]], streaming: bool
    ) -> None:
        """Use local endpointing if any selected recognizer only supplies final text."""
        super().__init__(factories, "stt")
        self.smart_turn = streaming
        self.provides_partials = self.names[0] not in FINAL_ONLY
        self.initial_text_timeout_s = 5.0
        self.final_timeout_s = len(self.names) * (
            MAX_COMMAND_MS / 1000 + FINAL_TIMEOUT_S
        )
        self.provider, self.model = self.names[0], ""
        self.request: Callable[[], int | None] = lambda: None
        self.sessions: set[_Session] = set()
        self.guard = threading.Lock()
        self.closed = False

    def open_stream(
        self, callback: Callable[[RecognitionEvent], None]
    ) -> RecognitionStream:
        """Start an isolated replay worker so model loading never blocks capture."""
        with self.guard:
            if self.closed:
                raise RuntimeError(
                    message("recognizer.the_transcription_client_has_closed")
                )
            session = _Session(self, callback, self.request())
            self.sessions.add(session)
            session.thread.start()
            return session

    def close(self) -> None:
        """Fence callbacks, drain replay workers and close every initialized client."""
        with self.guard:
            self.closed = True
            sessions = tuple(self.sessions)
        for session in sessions:
            session.cancel()
        for session in sessions:
            session.thread.join()
        for recognizer in self.instances.values():
            recognizer.close()


class _Session:
    """Single owner of provider stream operations, with thread-safe input and callbacks."""

    def __init__(
        self,
        owner: RecognitionCascade,
        callback: Callable[[RecognitionEvent], None],
        request: int | None,
    ) -> None:
        """Retain at most the existing capture limit in mono 16 kHz PCM16."""
        self.owner, self.callback, self.request = owner, callback, request
        self.condition = threading.Condition()
        self.pcm = bytearray()
        self.finished = self.cancelled = False
        self.stall: str | None = None
        self.thread = threading.Thread(
            target=copy_context().run,
            args=(self._run,),
            daemon=True,
            name="stt-cascade",
        )

    def send(self, pcm: bytes) -> None:
        """Retain accepted audio and wake the provider feeding thread."""
        with self.condition:
            if not self.finished and not self.cancelled:
                if len(self.pcm) + len(pcm) > MAX_BYTES:
                    raise ValueError(message("stt.audio_limit"))
                self.pcm.extend(pcm)
                self.condition.notify_all()

    def finish(self) -> None:
        """Deliver the endpoint after the active attempt consumes all captured audio."""
        with self.condition:
            self.finished = True
            self.condition.notify_all()

    def cancel(self) -> None:
        """Fence obsolete events and promptly wake the replay thread."""
        with self.condition:
            self.cancelled = True
            self.condition.notify_all()

    def stalled(self, reason: str) -> None:
        """Let the capture watchdog fail the active attempt while retaining its PCM."""
        with self.condition:
            self.stall = reason
            self.condition.notify_all()

    def _attempt(self, name: str) -> RecognitionEvent | None:
        """Keep one cursor per attempt and fence callbacks when that attempt ends."""
        terminal: RecognitionEvent | None = None
        retired = False

        def notify(event: RecognitionEvent) -> None:
            """Serialize terminal events with cancellation and provider replacement."""
            nonlocal terminal
            with self.condition:
                if retired or self.cancelled or terminal is not None:
                    return
                if event["kind"] in ("done", "error"):
                    terminal = event
                    self.condition.notify_all()
                else:
                    self.callback(event)

        api = self.owner.get(name)
        api.smart_turn = self.owner.smart_turn
        if active() is not None:
            from xupon.voice_interaction.speech_input.observed import ObservedRecognizer

            observed = ObservedRecognizer(api)
            observed.request = lambda: self.request
            api = observed
        with self.condition:
            if self.cancelled:
                return None
        stream = api.open_stream(notify)
        cursor = 0
        deadline: float | None = None
        try:
            while True:
                with self.condition:
                    if self.cancelled or terminal is not None:
                        return terminal
                    if self.stall:
                        raise TimeoutError(self.stall)
                    chunk = bytes(self.pcm[cursor : cursor + CHUNK_BYTES])
                    if not chunk and (not self.finished or deadline is not None):
                        remaining = deadline - time.monotonic() if deadline else None
                        if remaining is not None and remaining <= 0:
                            raise TimeoutError(
                                message(
                                    "transcription.transcription_timed_out_while_finishing_try"
                                )
                            )
                        self.condition.wait(remaining)
                        continue
                if chunk:
                    stream.send(chunk)
                    cursor += len(chunk)
                    if name != self.owner.names[0] and name not in FINAL_ONLY:
                        # Pace historical data so a healthy cloud adapter's bounded
                        # send queue has time to drain on long utterances.
                        time.sleep(len(chunk) / (SAMPLE_RATE * 2))
                else:
                    stream.finish()
                    deadline = time.monotonic() + FINAL_TIMEOUT_S
        except TimeoutError as error:
            from xupon.voice_interaction.speech_input.observed import ObservedStream

            if isinstance(stream, ObservedStream):
                stream.attempt.finish("error", error=error)
            raise
        finally:
            with self.condition:
                retired = True
            stream.cancel()

    def _run(self) -> None:
        """Advance on errors, and publish exactly one terminal result."""
        try:
            for name in self.owner.names:
                with self.condition:
                    if self.cancelled:
                        return
                    self.stall = None
                    if name != self.owner.names[0]:
                        self.callback(
                            RecognitionEvent(
                                kind="retrying",
                                provides_partials=name not in FINAL_ONLY,
                            )
                        )
                try:
                    with in_turn(self.request):
                        result = self._attempt(name)
                except Exception as error:
                    result = RecognitionEvent(kind="error", message=str(error))
                with self.condition:
                    if self.cancelled or result is None:
                        return
                    if result["kind"] != "error" or name == self.owner.last:
                        self.callback(result)
                        return
        finally:
            with self.owner.guard:
                self.owner.sessions.discard(self)
