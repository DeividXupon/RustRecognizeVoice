"""Measure the existing recognition stream contract at its creation and completion."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from xupon.storage.provider_details import (
    ProviderDetails,
    ProviderResponse,
    error_message,
    record_failure,
)
from xupon.storage.telemetry import active, record_provider
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_input.ports import (
    RecognitionEvent,
    RecognitionStream,
    SpeechRecognizer,
)
from xupon.voice_interaction.speech_input.transcription import (
    STREAM_IDLE_S,
    CommandTranscriber,
)


class _Attempt:
    """Record one terminal state even when cancellation races a provider callback."""

    def __init__(self, api: SpeechRecognizer, worker_turn: int | None) -> None:
        """Capture the clock and correlation ID before opening the provider stream."""
        self.api, self.turn = api, worker_turn
        self.at, self.start = time.time(), time.monotonic()
        self.lock = threading.Lock()
        self.finished = False

    def finish(
        self,
        outcome: str,
        *,
        message: str = "",
        response: ProviderResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        """Publish one attempt and retain the reason or response only for a failure."""
        with self.lock:
            if self.finished:
                return
            self.finished = True
        details: ProviderDetails = {"operation": "transcribe"}
        if outcome == "error":
            if response:
                details["response"] = response
            if "body" not in details.get("response", {}) and (
                reason := error_message(message)
            ):
                details["local_error"] = reason
            if error:
                record_failure(details, error)
        record_provider(
            self.api.provider,
            "stt",
            self.api.model,
            self.at,
            round((time.monotonic() - self.start) * 1000, 2),
            outcome,
            "recognition_failed" if outcome == "error" else None,
            None,
            self.turn,
            None,
            diagnostics=details,
        )


class ObservedStream:
    """Relay recognition input and mark an abandoned provider attempt."""

    def __init__(self, stream: RecognitionStream, attempt: _Attempt) -> None:
        """Bind the provider stream to its one diagnostics record."""
        self.stream, self.attempt = stream, attempt

    def send(self, pcm: bytes) -> None:
        """Forward PCM and observe a provider transport failure."""
        try:
            self.stream.send(pcm)
        except Exception as error:
            self.attempt.finish("error", error=error)
            raise

    def finish(self) -> None:
        """Request a final result from the selected recognition provider."""
        try:
            self.stream.finish()
        except Exception as error:
            self.attempt.finish("error", error=error)
            raise

    def cancel(self) -> None:
        """Abandon the stream and fence any late completion."""
        self.attempt.finish("cancelled")
        self.stream.cancel()


class ObservedRecognizer:
    """Attach measurement to the provider without changing capture or endpoint policy."""

    def __init__(self, api: SpeechRecognizer) -> None:
        """Preserve the provider's configured capability and mutable endpoint flag."""
        self.api = api
        self.provider, self.model = api.provider, api.model
        self.provides_partials = getattr(api, "provides_partials", True)
        self.request: Callable[[], int | None] = lambda: None
        self.initial_text_timeout_s = getattr(
            api, "initial_text_timeout_s", STREAM_IDLE_S
        )

    @property
    def smart_turn(self) -> bool:
        """Read the provider's selected endpoint mode."""
        return self.api.smart_turn

    @smart_turn.setter
    def smart_turn(self, value: bool) -> None:
        """Preserve capture's selection of semantic turn detection."""
        self.api.smart_turn = value

    def open_stream(
        self, callback: Callable[[RecognitionEvent], None]
    ) -> RecognitionStream:
        """Open and observe a stream under the turn that requested it."""
        attempt = _Attempt(self.api, self.request())

        def observed(result: RecognitionEvent) -> None:
            """Observe final or error events before forwarding the unchanged result."""
            if result["kind"] == "error":
                result = result.copy()
                response = result.pop("diagnostic", None)
                attempt.finish(
                    "error", message=result.get("message", ""), response=response
                )
            elif result["kind"] == "done":
                attempt.finish("done")
            callback(result)

        try:
            return ObservedStream(self.api.open_stream(observed), attempt)
        except Exception as error:
            attempt.finish("error", error=error)
            raise

    def close(self) -> None:
        """Release the underlying recognizer."""
        self.api.close()


def transcriber(
    api: SpeechRecognizer,
    emit: EventPublisher,
    *,
    smart_turn: bool = False,
    listening_feedback: bool = False,
    hesitation_ms: int = 8000,
    audio_ready: Callable[[int, bytes], None] | None = None,
) -> CommandTranscriber:
    """Construct the capture coordinator with diagnostics for installed voice workflows."""
    from xupon.voice_interaction.speech_input.cascade import RecognitionCascade

    observed = (
        ObservedRecognizer(api)
        if active() is not None and not isinstance(api, RecognitionCascade)
        else None
    )
    command = CommandTranscriber(
        observed or api,
        emit,
        smart_turn=smart_turn,
        listening_feedback=listening_feedback,
        hesitation_ms=hesitation_ms,
        audio_ready=audio_ready,
    )
    if observed is not None:
        observed.request = lambda: command.request_id
    if isinstance(api, RecognitionCascade):
        api.request = lambda: command.request_id
    return command
