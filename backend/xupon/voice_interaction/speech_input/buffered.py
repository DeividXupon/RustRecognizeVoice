"""Buffer one bounded utterance for recognizers that return only a final transcript."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from xupon.storage.provider_details import failure_response
from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.command import MAX_COMMAND_MS, SAMPLE_RATE
from xupon.voice_interaction.speech_input.ports import RecognitionEvent

MAX_PCM_BYTES = MAX_COMMAND_MS * SAMPLE_RATE * 2 // 1000


class SpeechError(RuntimeError):
    """A localized recognition failure safe for the terminal and dashboard."""


class BufferedSpeech:
    """Own one inference worker for final-only recognition in either pipeline."""

    provider: str
    model: str
    unavailable_message: str
    provides_partials = False

    def __init__(
        self, transcribe: Callable[[bytearray], str], *, smart_turn: bool = False
    ) -> None:
        """Run each committed transcription away from the capture thread."""
        self._transcribe = transcribe
        self.smart_turn = smart_turn
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix=self.provider
        )
        self._lock = threading.Lock()
        self._closed = False
        self._streams: set[BufferedSpeechStream] = set()

    def open_stream(
        self, callback: Callable[[RecognitionEvent], None]
    ) -> BufferedSpeechStream:
        """Allocate a buffer for one utterance and defer inference until finish."""
        with self._lock:
            if self._closed:
                raise SpeechError(
                    localized("recognizer.the_transcription_client_has_closed")
                )
            stream = BufferedSpeechStream(self, callback)
            self._streams.add(stream)
            return stream

    def close(self) -> None:
        """Reject new streams and discard pending work. Active inference can finish."""
        with self._lock:
            self._closed = True
            streams = tuple(self._streams)
        for stream in streams:
            stream.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _release(self, stream: BufferedSpeechStream) -> None:
        """Stop tracking a completed or cancelled utterance."""
        with self._lock:
            self._streams.discard(stream)


class BufferedSpeechStream:
    """Collect ordered PCM and deliver one final event after capture commits it."""

    def __init__(
        self, api: BufferedSpeech, callback: Callable[[RecognitionEvent], None]
    ) -> None:
        """Allocate PCM storage and synchronize state with the inference worker."""
        self._api = api
        self._callback = callback
        self._audio = bytearray()
        self._lock = threading.RLock()
        self._cancelled = False
        self._job: Future[None] | None = None

    def send(self, pcm: bytes) -> None:
        """Append PCM16 up to the capture duration limit."""
        with self._lock:
            if self._job is not None or self._cancelled:
                return
            if len(pcm) % 2:
                raise SpeechError(
                    localized("transcription.commands_must_contain_16_bit_pcm")
                )
            if len(self._audio) + len(pcm) > MAX_PCM_BYTES:
                raise SpeechError(localized("stt.audio_limit"))
            self._audio.extend(pcm)

    def finish(self) -> None:
        """Schedule one final inference without blocking capture."""
        with self._lock:
            if self._job is None and not self._cancelled:
                self._job = self._api._executor.submit(self._recognize)

    def cancel(self) -> None:
        """Discard buffered PCM, remove queued work and suppress obsolete results."""
        with self._lock:
            self._cancelled = True
            self._audio.clear()
            if self._job is not None:
                self._job.cancel()
        self._api._release(self)

    def _recognize(self) -> None:
        """Transcribe one utterance and release it even if delivery fails."""
        try:
            with self._lock:
                if self._cancelled:
                    return
                pcm, self._audio = self._audio, bytearray()
            try:
                text = self._api._transcribe(pcm).strip()
                result: RecognitionEvent = {"kind": "done", "text": text}
            except Exception as error:
                result = {
                    "kind": "error",
                    "message": str(error)
                    if isinstance(error, SpeechError)
                    else localized(self._api.unavailable_message),
                }
                if diagnostic := failure_response(error):
                    result["diagnostic"] = diagnostic
            with self._lock:
                if not self._cancelled:
                    self._callback(result)
        finally:
            self._api._release(self)
