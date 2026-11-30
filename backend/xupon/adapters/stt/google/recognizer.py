"""Adapt Google Speech streams and final transcripts to the local recognition contract."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from google.cloud import speech_v1

import queue
import threading
import time
from collections.abc import Callable, Iterable, Iterator

from xupon.adapters.auth.google.project import resolve_project
from xupon.bootstrap.regional import message as localized, regional
from xupon.storage.provider_details import (
    ProviderFailure,
    failure_response,
    payload_details,
)
from xupon.voice_interaction.speech_input.ports import RecognitionEvent
from xupon.voice_interaction.capture.command import SAMPLE_RATE, SILENCE_MS


def duration_ms(duration: timedelta) -> int:
    """Round a protobuf duration to integer milliseconds for timeline comparisons."""
    return round(duration.total_seconds() * 1000)


class Transcript:
    """Keep finalized text and replace interim hypotheses as recognition results arrive."""

    def __init__(self) -> None:
        """Start with empty segments and zero offsets measured from the beginning of the utterance."""
        self.final: list[str] = []
        self.interim: list[str] = []
        self.final_end_ms = 0
        self.word_end_ms = 0
        self.result_end_ms = 0

    @property
    def text(self) -> str:
        """Join the committed prefix and latest provisional suffix for display."""
        return " ".join(self.final + self.interim).strip()

    def update(self, results: Iterable[speech_v1.StreamingRecognitionResult]) -> None:
        """Ignore duplicate offsets and advance the final boundary only on committed results."""
        self.interim = []
        for result in results:
            end_ms = duration_ms(result.result_end_time)
            self.result_end_ms = max(self.result_end_ms, end_ms)
            if not result.alternatives or end_ms <= self.final_end_ms:
                continue
            alternative = result.alternatives[0]
            text = alternative.transcript.strip()
            if alternative.words:
                self.word_end_ms = max(
                    self.word_end_ms, duration_ms(alternative.words[-1].end_time)
                )
            if result.is_final:
                self.final.append(text)
                self.final_end_ms = end_ms
            else:
                self.interim.append(text)


class GoogleSpeech:
    """Provide streaming recognition and reuse the client in smart-turn mode."""

    provider = "google"
    model = "latest_long"

    def __init__(self, project: str | None = None, smart_turn: bool = False) -> None:
        """Resolve the project and select credentials for the configured endpointing mode."""
        # Check dependencies and credentials before announcing availability.
        from google.cloud import speech_v1
        from xupon.adapters.auth.google.credentials import (
            SharedGoogleCredentials,
            get_google_auth,
        )

        self.speech = speech_v1
        self.smart_turn = smart_turn
        self.project = resolve_project(project)
        self.auth = get_google_auth()
        self._client: StreamingClient | None = None
        self._client_lock = threading.Lock()
        self._closed = False
        if smart_turn:
            self.credentials = SharedGoogleCredentials(self.auth, self.project)
        else:
            self.auth.access_token()

    def client(self) -> StreamingClient:
        """Return the shared smart-turn client or create a fresh client for this utterance."""
        from google.oauth2.credentials import Credentials

        if self.smart_turn:
            with self._client_lock:
                if self._closed:
                    raise RuntimeError(
                        localized("recognizer.the_transcription_client_has_closed")
                    )
                if self._client is None:
                    self._client = cast(
                        StreamingClient,
                        self.speech.SpeechClient(credentials=self.credentials),
                    )
                return self._client

        # Obtain a current token on the network thread so capture continues.
        credentials = Credentials(
            token=self.auth.access_token(), quota_project_id=self.project
        )
        return cast(StreamingClient, self.speech.SpeechClient(credentials=credentials))

    def close(self) -> None:
        """Release the shared gRPC transport under the client lock."""
        with self._client_lock:
            self._closed = True
            if self._client is not None:
                self._client.transport.close()
                self._client = None

    def config(self) -> speech_v1.StreamingRecognitionConfig:
        """Configure mono capture, interim results and the speech activity timeout for the current locale."""
        timeouts = {"speech_start_timeout": {"seconds": 5}}
        if not self.smart_turn:
            timeouts["speech_end_timeout"] = {
                "seconds": SILENCE_MS // 1000,
                "nanos": (SILENCE_MS % 1000) * 1_000_000,
            }
        return self.speech.StreamingRecognitionConfig(
            config=self.speech.RecognitionConfig(
                encoding=self.speech.RecognitionConfig.AudioEncoding.LINEAR16,
                sample_rate_hertz=SAMPLE_RATE,
                audio_channel_count=1,
                language_code=regional().speech_language,
                model="latest_long",
                enable_automatic_punctuation=True,
                enable_word_time_offsets=True,
            ),
            interim_results=True,
            enable_voice_activity_events=True,
            # The streaming coordinator owns endpointing. Google's latest_long model also requires
            # single_utterance to be disabled.
            voice_activity_timeout=timeouts,
        )

    def open_stream(self, callback: Callable[[RecognitionEvent], None]) -> SpeechStream:
        """Start a dedicated capture consumer and deliver progress through callback."""
        return SpeechStream(self, callback)


def cloud_error(error: Exception) -> str:
    """Translate gRPC status into a user-facing message without exposing remote details."""
    from google.api_core import exceptions

    if isinstance(error, (exceptions.Unauthenticated, exceptions.Unauthorized)):
        return localized("credentials.connect_google_in_dashboard")
    if isinstance(error, exceptions.PermissionDenied):
        return localized("recognizer.check_the_speech_to_text_api")
    if isinstance(error, exceptions.ResourceExhausted):
        return localized("recognizer.google_speech_to_text_quota_reached")
    if isinstance(error, exceptions.InvalidArgument):
        return localized("recognizer.google_rejected_the_audio_streaming_configuration")
    # Keep gRPC messages, headers and credentials out of terminal events and logs.
    return localized("recognizer.google_speech_to_text_did_not")


class RecognitionResponses(Protocol):
    """Cancellable gRPC response iterator for one utterance."""

    def cancel(self) -> object:
        """Interrupt the underlying RPC."""
        ...

    def __iter__(self) -> Iterator[speech_v1.StreamingRecognizeResponse]:
        """Yield recognition messages until the server closes the RPC."""
        ...


class SpeechTransport(Protocol):
    """Lifecycle of the gRPC transport acquired for batch or smart-turn use."""

    def close(self) -> None:
        """Release the underlying gRPC channel."""
        ...


class StreamingClient(Protocol):
    """The SDK's public SpeechHelpers mixin adds the config argument and cancellable response."""

    @property
    def transport(self) -> SpeechTransport:
        """Return the channel owner for explicit shutdown."""
        ...

    def streaming_recognize(
        self,
        *,
        config: speech_v1.StreamingRecognitionConfig,
        requests: Iterator[speech_v1.StreamingRecognizeRequest],
        retry: None,
        timeout: float,
    ) -> RecognitionResponses:
        """Send the configuration before the first audio chunk and return the active RPC."""
        ...


class SpeechStream:
    """Feed gRPC from a bounded queue so network delays cannot block the capture thread."""

    def __init__(
        self, api: GoogleSpeech, callback: Callable[[RecognitionEvent], None]
    ) -> None:
        """Start one recognizer thread and retain cancellation and endpoint signals."""
        self.api = api
        self.callback = callback
        self.audio: queue.Queue[bytes] = queue.Queue(
            maxsize=50
        )  # Allow up to four seconds of backlog while preserving all captured audio.
        self.finishing = threading.Event()
        self.cancelled = threading.Event()
        self.responses: RecognitionResponses | None = None
        self.thread = threading.Thread(
            target=self._run, name="google-speech", daemon=True
        )
        self.thread.start()

    def send(self, pcm: bytes) -> None:
        """Queue captured PCM or fail when the consumer falls too far behind."""
        if self.finishing.is_set() or self.cancelled.is_set():
            return
        # Bound request size while allowing the sender to recover the onset of speech.
        for offset in range(0, len(pcm), 2560):
            try:
                self.audio.put_nowait(pcm[offset : offset + 2560])
            except queue.Full as error:
                raise RuntimeError(
                    localized("recognizer.the_connection_fell_behind_the_audio")
                ) from error

    def finish(self) -> None:
        """Tell the request iterator to drain and stop at the local endpoint."""
        self.finishing.set()

    def cancel(self) -> None:
        """Stop consuming samples and cancel an active gRPC call."""
        self.cancelled.set()
        self.finishing.set()
        if self.responses is not None:
            self.responses.cancel()

    def _requests(self) -> Iterator[speech_v1.StreamingRecognizeRequest]:
        """Yield queued PCM in order until the utterance ends or is cancelled."""
        deadline = time.monotonic()
        while not self.cancelled.is_set():
            try:
                pcm = self.audio.get(timeout=0.05)
            except queue.Empty:
                if self.finishing.is_set():
                    return
                continue
            if self.cancelled.wait(max(0, deadline - time.monotonic())):
                return
            yield self.api.speech.StreamingRecognizeRequest(audio_content=pcm)
            # Pace the backlog because Google measures elapsed audio from bytes received.
            deadline = max(deadline, time.monotonic()) + len(pcm) / (SAMPLE_RATE * 2)

    def _run(self) -> None:
        """Publish transcripts and endpoint events and close a per-utterance client on exit."""
        client = None
        transcript = Transcript()
        try:
            client = self.api.client()
            if self.cancelled.is_set():
                return
            self.responses = client.streaming_recognize(
                config=self.api.config(),
                requests=self._requests(),
                retry=None,
                timeout=45,
            )
            assert self.responses is not None
            if self.cancelled.is_set():
                self.responses.cancel()
                return
            self.callback({"kind": "streaming"})
            for response in self.responses:
                if self.cancelled.is_set():
                    return
                if response.error.code:
                    from google.api_core.exceptions import from_grpc_status

                    rpc_error: Callable[[int, str], Exception] = from_grpc_status
                    remote = getattr(response.error, "message", "")
                    details = payload_details(remote) if isinstance(remote, str) else {}
                    raise rpc_error(
                        response.error.code, "Speech streaming failed"
                    ) from ProviderFailure(
                        {
                            "reason": "provider_error",
                            "provider_code": response.error.code,
                            **details,
                        }
                    )
                if response.results:
                    transcript.update(response.results)
                    self.callback(
                        {
                            "kind": "partial",
                            "text": transcript.text,
                            "word_end_ms": transcript.word_end_ms,
                            "result_end_ms": transcript.result_end_ms,
                        }
                    )
                if response.speech_event_type in (1, 4):
                    if getattr(self.api, "smart_turn", False) is not True:
                        self.finish()
                    self.callback({"kind": "endpoint"})
            if not self.cancelled.is_set():
                # Publish only committed text as the final transcript.
                self.callback(
                    {"kind": "done", "text": " ".join(transcript.final).strip()}
                )
        except Exception as error:
            if not self.cancelled.is_set():
                event: RecognitionEvent = {
                    "kind": "error",
                    "message": cloud_error(error),
                }
                if failure := failure_response(error):
                    event["diagnostic"] = failure
                elif (
                    isinstance(remote := getattr(error, "message", None), str)
                    and remote
                ):
                    event["diagnostic"] = {
                        "reason": "provider_error",
                        **payload_details(remote),
                    }
                self.callback(event)
        finally:
            if (
                client is not None
                and getattr(self.api, "smart_turn", False) is not True
            ):
                client.transport.close()
