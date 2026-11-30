"""Send ordered audio to Scribe and expose transcript events while Xupon controls the endpoint."""

from __future__ import annotations

import asyncio
import base64
import json
import queue
import threading
from collections.abc import Callable
from contextlib import suppress
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus

from xupon.adapters.auth.elevenlabs.credentials import (
    credential_location,
    load_api_key,
    validate_api_key,
)
from xupon.bootstrap.regional import message as localized, regional
from xupon.storage.provider_details import (
    ProviderFailure,
    ProviderResponse,
    failure_response,
    payload_details,
)
from xupon.voice_interaction.speech_input.ports import RecognitionEvent

SAMPLE_RATE = 16_000
CHUNK_BYTES = 2_560
MIN_AUDIO_BYTES = SAMPLE_RATE * 2 * 2
URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
MODEL = "scribe_v3_live"


class SpeechError(RuntimeError):
    """A display-safe recognition failure with no raw provider response."""


def speech_error(kind: object) -> str:
    """Map a provider failure code to a localized message suitable for the terminal."""
    known = (
        "auth_error",
        "quota_exceeded",
        "unaccepted_terms",
        "rate_limited",
        "resource_exhausted",
        "invalid_request",
        "input_error",
        "chunk_size_exceeded",
        "queue_overflow",
        "commit_throttled",
        "insufficient_audio_activity",
        "session_time_limit_exceeded",
        "timeout",
        "invalid_response",
    )
    return localized(f"stt.{kind}") if kind in known else localized("stt.unavailable")


class ElevenSpeech:
    """Own Scribe streams and release them together when the worker shuts down."""

    provider = "ElevenLabs"
    # Allow for at least two seconds of audio plus processing before the first partial result.
    initial_text_timeout_s = 5.0

    def __init__(
        self,
        model: str = MODEL,
        smart_turn: bool = False,
        api_key: str | None = None,
        ws_connect: type[connect] | None = None,
    ) -> None:
        """Validate the model and credential before accepting capture."""
        if model not in ("scribe_v3_live", "scribe_v2_realtime"):
            raise SpeechError(
                localized("recognizer.invalid_elevenlabs_transcription_model")
            )
        self.model = model
        self.smart_turn = smart_turn
        self._key = (
            load_api_key(credential_location())
            if api_key is None
            else validate_api_key(api_key)
        )
        self.ws_connect = ws_connect or connect
        self._lock = threading.Lock()
        self._streams: set[ElevenSpeechStream] = set()
        self._closed = False

    def open_stream(
        self, callback: Callable[[RecognitionEvent], None]
    ) -> ElevenSpeechStream:
        """Start a recognizer thread for one utterance. Raise SpeechError after shutdown."""
        with self._lock:
            if self._closed:
                raise SpeechError(
                    localized("recognizer.the_transcription_client_has_closed")
                )
            stream = ElevenSpeechStream(self, callback)
            self._streams.add(stream)
            stream.thread.start()
        return stream

    def _released(self, stream: ElevenSpeechStream) -> None:
        """Remove a finished stream under the same lock used to open it."""
        with self._lock:
            self._streams.discard(stream)

    def close(self) -> None:
        """Prevent new streams and cancel every stream still registered."""
        with self._lock:
            self._closed = True
            streams = tuple(self._streams)
        for stream in streams:
            stream.cancel()


class ElevenSpeechStream:
    """Send captured PCM from a bounded queue and report text on a dedicated event loop."""

    def __init__(
        self, api: ElevenSpeech, callback: Callable[[RecognitionEvent], None]
    ) -> None:
        """Start one worker thread and track finish, cancellation and completion separately."""
        self.api, self.callback = api, callback
        self.audio: queue.Queue[bytes] = queue.Queue(
            maxsize=50
        )  # Buffer up to four seconds to preserve phonemes while the sender catches up.
        self.finishing = threading.Event()
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.task: asyncio.Task[None] | None = None
        self.thread = threading.Thread(
            target=self._run, name="eleven-speech", daemon=True
        )

    def send(self, pcm: bytes) -> None:
        """Queue PCM without blocking capture. Fail the stream if backpressure would lose speech."""
        if self.finishing.is_set() or self.cancelled.is_set() or self.finished.is_set():
            return
        if len(pcm) % 2:
            raise SpeechError(
                localized("transcription.commands_must_contain_16_bit_pcm")
            )
        for offset in range(0, len(pcm), CHUNK_BYTES):
            try:
                self.audio.put_nowait(bytes(pcm[offset : offset + CHUNK_BYTES]))
            except queue.Full:
                self.cancel()
                raise SpeechError(localized("stt.queue_overflow")) from None

    def finish(self) -> None:
        """Drain queued samples and request one final transcript."""
        self.finishing.set()

    def cancel(self) -> None:
        """Interrupt pending network work and prevent further callbacks."""
        self.cancelled.set()
        self.finishing.set()
        if self.loop is not None and self.task is not None:
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.task.cancel)

    def _emit(self, result: RecognitionEvent) -> None:
        """Publish only while this utterance still owns its recognition stream."""
        if not self.cancelled.is_set():
            self.callback(result)

    def _failure(self, message: str, details: ProviderResponse | None = None) -> None:
        """Attach provider diagnostics separately from the terminal message."""
        event: RecognitionEvent = {"kind": "error", "message": message}
        if details:
            event["diagnostic"] = details
        self._emit(event)

    def _run(self) -> None:
        """Drive the WebSocket session on its thread and sanitize remote failures before publishing."""
        try:
            asyncio.run(self._session())
        except asyncio.CancelledError:
            pass
        except InvalidStatus as error:
            status = error.response.status_code
            kind = {
                401: "auth_error",
                403: "auth_error",
                402: "quota_exceeded",
                429: "rate_limited",
                400: "invalid_request",
                422: "invalid_request",
            }.get(status)
            self._failure(
                speech_error(kind),
                {
                    "reason": "http_error",
                    "http_status": status,
                    **payload_details(
                        bytes(getattr(error.response, "body", None) or b""),
                        credentials=(self.api._key,),
                    ),
                },
            )
        except SpeechError as error:
            self._failure(str(error), failure_response(error))
        except TimeoutError:
            self._failure(speech_error("timeout"), {"reason": "timeout"})
        except Exception as error:
            self._failure(speech_error(None), failure_response(error))
        finally:
            self.finished.set()
            self.api._released(self)

    @staticmethod
    def _parse(raw: str | bytes) -> dict[str, object]:
        """Require a JSON object with a string message type. Raise SpeechError for malformed frames."""
        try:
            message = json.loads(raw)
        except (ValueError, TypeError, UnicodeError):
            raise SpeechError(speech_error("invalid_response")) from None
        if not isinstance(message, dict) or not isinstance(
            message.get("message_type"), str
        ):
            raise SpeechError(speech_error("invalid_response"))
        return message

    def _raise_error(self, message: dict[str, object]) -> None:
        """Turn recognized server failures into display-safe SpeechError instances."""
        kind = message["message_type"]
        if kind in {
            "error",
            "auth_error",
            "quota_exceeded",
            "transcriber_error",
            "input_error",
            "invalid_request",
            "commit_throttled",
            "unaccepted_terms",
            "rate_limited",
            "queue_overflow",
            "resource_exhausted",
            "session_time_limit_exceeded",
            "chunk_size_exceeded",
            "insufficient_audio_activity",
        }:
            details = payload_details(json.dumps(message), credentials=(self.api._key,))
            raise SpeechError(speech_error(kind)) from ProviderFailure(
                {"reason": "provider_error", **details}
            )

    async def _session(self) -> None:
        """Wait for session_started, then run send and receive together so either failure ends the session."""
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        if self.cancelled.is_set():
            return
        url = (
            URL
            + "?"
            + urlencode(
                {
                    "model_id": self.api.model,
                    "audio_format": "pcm_16000",
                    "language_code": regional().speech_code,
                    "commit_strategy": "manual",
                }
            )
        )
        socket = await self.api.ws_connect(
            url,
            additional_headers={"xi-api-key": self.api._key},
            open_timeout=5,
            close_timeout=1,
            max_queue=16,
            max_size=1_000_000,
        )
        sender = receiver = None
        commit_sent = asyncio.Event()
        try:
            # Wait for the Scribe session acknowledgement before reporting that streaming has
            # started.
            async with asyncio.timeout(5):
                while True:
                    message = self._parse(await socket.recv())
                    self._raise_error(message)
                    if message["message_type"] == "session_started":
                        break
                    if message["message_type"] != "warning":
                        raise SpeechError(speech_error("invalid_response"))
            self._emit({"kind": "streaming"})
            sender = asyncio.create_task(self._send_audio(socket, commit_sent))
            receiver = asyncio.create_task(self._receive_text(socket, commit_sent))
            # Surface send failures even when the receiver is still waiting for a transcript.
            done, _ = await asyncio.wait(
                (sender, receiver), return_when=asyncio.FIRST_COMPLETED
            )
            if sender in done:
                await sender
                async with asyncio.timeout(10):
                    await receiver
            else:
                await receiver
        finally:
            for task in (sender, receiver):
                if task is not None:
                    task.cancel()
            await asyncio.gather(
                *(task for task in (sender, receiver) if task is not None),
                return_exceptions=True,
            )
            with suppress(Exception, asyncio.CancelledError):
                async with asyncio.timeout(1):
                    await socket.close()

    async def _chunk(
        self, socket: ClientConnection, pcm: bytes, commit: bool = False
    ) -> None:
        """Send one base64 PCM16 chunk with the stream rate and optional commit marker."""
        async with asyncio.timeout(5):
            await socket.send(
                json.dumps(
                    {
                        "message_type": "input_audio_chunk",
                        "audio_base_64": base64.b64encode(pcm).decode("ascii"),
                        "sample_rate": SAMPLE_RATE,
                        "commit": commit,
                    }
                )
            )

    async def _send_audio(
        self, socket: ClientConnection, commit_sent: asyncio.Event
    ) -> None:
        """Drain capture before commit. Pad short utterances after endpointing to satisfy Scribe's audio minimum."""
        sent_bytes = 0
        while not self.cancelled.is_set():
            try:
                pcm = self.audio.get_nowait()
            except queue.Empty:
                if self.finishing.is_set():
                    # Scribe starts processing after two seconds of audio. Pad short commands with
                    # silence only after the local endpoint closes the microphone.
                    if sent_bytes < MIN_AUDIO_BYTES:
                        for offset in range(sent_bytes, MIN_AUDIO_BYTES, CHUNK_BYTES):
                            await self._chunk(
                                socket,
                                bytes(min(CHUNK_BYTES, MIN_AUDIO_BYTES - offset)),
                            )
                            await asyncio.sleep(0)
                    commit_sent.set()
                    await self._chunk(socket, b"", commit=True)
                    return
                await asyncio.sleep(0.01)
                continue
            await self._chunk(socket, pcm)
            sent_bytes += len(pcm)
            await asyncio.sleep(0)

    async def _receive_text(
        self, socket: ClientConnection, commit_sent: asyncio.Event
    ) -> None:
        """Accumulate committed segments and replace partial text. Finish only after the local commit."""
        final = []
        while True:
            message = self._parse(await socket.recv())
            self._raise_error(message)
            kind = message["message_type"]
            if kind not in ("partial_transcript", "committed_transcript"):
                # Timestamp mode emits a second event for the same segment. Consume the plain
                # committed event once.
                continue
            text = message.get("text")
            if not isinstance(text, str):
                raise SpeechError(speech_error("invalid_response"))
            text = text.strip()
            if kind == "committed_transcript":
                if text:
                    final.append(text)
                if commit_sent.is_set():
                    self._emit({"kind": "done", "text": " ".join(final)})
                    return
                self._emit({"kind": "partial", "text": " ".join(final)})
            else:
                self._emit(
                    {"kind": "partial", "text": " ".join(final + [text]).strip()}
                )
