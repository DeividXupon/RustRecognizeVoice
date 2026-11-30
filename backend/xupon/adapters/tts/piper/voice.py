"""Synthesize speech through a separately installed Piper server on loopback."""

import asyncio
import io
import os
import re
import wave
from collections.abc import AsyncGenerator, AsyncIterable, Iterator
from contextlib import aclosing
from threading import Event

import httpx
import numpy as np
import soxr
from numpy.typing import NDArray

from xupon.bootstrap.regional import message
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    read_sync_error_response,
)
from xupon.storage.spans import measure
from xupon.voice_interaction.speech_output.audio import MAX_AUDIO_BYTES, validate_wav
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError
from xupon.voice_interaction.speech_output.reactions import prepare_speech

SAMPLE_RATE = 24000
MAX_PCM_BYTES = SAMPLE_RATE * 2 * 240
MAX_TEXT_CHARS = 5000
# Limit the work Piper can still be doing after the client closes an interrupted request.
MAX_SEGMENT_CHARS = 400
TIMEOUT = httpx.Timeout(30, connect=2)
_DIRECTION = re.compile(r"\[[^\[\]]*\]")
_SENTENCE_END = re.compile(r"[.!?](?=\s)|\n")


def _endpoint() -> str:
    """Resolve the local server port without allowing speech to leave loopback."""
    port = os.getenv("XUPON_PIPER_PORT", "").strip() or "5000"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise VoiceError(message("tts.piper_port"))
    return f"http://127.0.0.1:{int(port)}/synthesize"


class _Segments:
    """Group incremental text into bounded chunks without speaking performance directions."""

    def __init__(self) -> None:
        """Start a new reply with no consumed text or pending segment."""
        self.pending = ""
        self.size = 0

    def feed(self, text: str, *, final: bool = False) -> Iterator[str]:
        """Yield complete sentences and cut long fragments at whitespace when possible."""
        self.size += len(text)
        if self.size > MAX_TEXT_CHARS:
            raise VoiceError(message("streaming.the_reply_and_its_performance_tags"))

        # The turn parser escapes literal brackets. Save a split direction until it closes.
        plain, opening, direction = _DIRECTION.sub(" ", self.pending + text).partition(
            "["
        )
        while plain:
            match = _SENTENCE_END.search(plain, 0, MAX_SEGMENT_CHARS + 1)
            if match is not None and match.end() <= MAX_SEGMENT_CHARS:
                end = match.end()
            elif len(plain) > MAX_SEGMENT_CHARS:
                words = plain[: MAX_SEGMENT_CHARS + 1].rsplit(maxsplit=1)
                end = len(words[0]) if len(words) > 1 else MAX_SEGMENT_CHARS
            elif final:
                end = len(plain)
            else:
                break
            segment, plain = plain[:end].strip(), plain[end:].lstrip()
            if any(character.isalnum() for character in segment):
                yield segment
        self.pending = plain + opening + direction


async def _stream_segments(source: AsyncIterable[str]) -> AsyncGenerator[str, None]:
    """Flush the last phrase when the upstream writer completes."""
    segments = _Segments()
    async for text in source:
        if not isinstance(text, str):
            raise VoiceError(
                message("streaming.invalid_text_fragment_for_speech_synthesis")
            )
        for segment in segments.feed(text):
            yield segment
    for segment in segments.feed("", final=True):
        yield segment


def _extend(audio: bytearray, chunk: bytes, limit: int) -> None:
    """Keep received or assembled audio within the turn's byte budget."""
    if len(audio) + len(chunk) > limit:
        raise VoiceError(message("audio.the_speech_service_returned_invalid_audio"))
    audio.extend(chunk)


def _pcm(audio: bytearray) -> bytes:
    """Decode a complete mono PCM16 WAV and resample the voice's native rate to 24 kHz."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            if (
                audio[:4] != b"RIFF"
                or int.from_bytes(audio[4:8], "little") + 8 != len(audio)
                or (wav.getnchannels(), wav.getsampwidth(), wav.getcomptype())
                != (1, 2, "NONE")
                or not 8000 <= rate <= 96000
                or not 0 < frames <= rate * 240
            ):
                raise ValueError()
            pcm = wav.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError()
            if rate == SAMPLE_RATE:
                return pcm
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.int16, copy=False)
            normalized: NDArray[np.int16] = soxr.resample(
                samples, rate, SAMPLE_RATE, quality="MQ"
            )
            return normalized.astype("<i2", copy=False).tobytes()
    except (ValueError, wave.Error, EOFError) as error:
        raise VoiceError(
            message("audio.the_speech_service_returned_invalid_audio")
        ) from error


def _check_cancelled(cancelled: Event) -> None:
    """Discard work from a legacy turn that no longer owns playback."""
    if cancelled.is_set():
        raise Cancelled()


def _error_response(response: httpx.Response) -> bool:
    """Treat a JSON response as an error even if an audio endpoint reports success."""
    media_type = (
        response.headers.get("content-type", "").partition(";")[0].strip().lower()
    )
    return (
        not response.is_success
        or media_type == "application/json"
        or media_type.endswith("+json")
    )


class PiperVoice:
    """Use the server's loaded voice for incremental PCM or a complete legacy WAV."""

    provider = "piper"

    async def stream(
        self, text_iterator: AsyncIterable[str]
    ) -> AsyncGenerator[bytes, None]:
        """Request one segment at a time and stop issuing requests when playback cancels."""
        endpoint = _endpoint()
        total = 0
        try:
            async with (
                httpx.AsyncClient(timeout=TIMEOUT, trust_env=False) as client,
                aclosing(_stream_segments(text_iterator)) as segments,
            ):
                async for segment in segments:
                    pcm = await self._stream_segment(client, endpoint, segment)
                    total += len(pcm)
                    if total > MAX_PCM_BYTES:
                        raise VoiceError(
                            message("audio.the_speech_service_returned_invalid_audio")
                        )
                    yield pcm
        except (httpx.HTTPError, TimeoutError) as error:
            raise VoiceError(message("tts.piper_unavailable")) from error

    async def _stream_segment(
        self, client: httpx.AsyncClient, endpoint: str, text: str
    ) -> bytes:
        """Read one bounded WAV before returning any PCM for the segment."""
        audio = bytearray()
        async with asyncio.timeout(TIMEOUT.read):
            async with client.stream("POST", endpoint, json={"text": text}) as response:
                if _error_response(response):
                    raise VoiceError(
                        message("tts.piper_unavailable")
                    ) from ProviderFailure(
                        {
                            "reason": "provider_error"
                            if response.is_success
                            else "http_error",
                            **await read_error_response(response),
                        }
                    )
                async for chunk in response.aiter_bytes():
                    _extend(audio, chunk, MAX_AUDIO_BYTES)
        return await asyncio.to_thread(_pcm, audio)

    async def aclose(self) -> None:
        """Each stream owns and closes its HTTP client when the stream ends."""

    @measure("piper", "tts")
    def synthesize(self, text: str, cancelled: Event) -> bytes:
        """Assemble validated segments into a WAV and check cancellation before returning it."""
        _check_cancelled(cancelled)
        if len(text) > MAX_TEXT_CHARS:
            raise VoiceError(message("streaming.the_reply_and_its_performance_tags"))
        endpoint = _endpoint()
        _, speech = prepare_speech(text)
        pcm = bytearray()
        try:
            with httpx.Client(timeout=TIMEOUT, trust_env=False) as client:
                for segment in _Segments().feed(speech, final=True):
                    _check_cancelled(cancelled)
                    audio = bytearray()
                    with client.stream(
                        "POST", endpoint, json={"text": segment}
                    ) as response:
                        _check_cancelled(cancelled)
                        if _error_response(response):
                            raise VoiceError(
                                message("tts.piper_unavailable")
                            ) from ProviderFailure(
                                {
                                    "reason": "provider_error"
                                    if response.is_success
                                    else "http_error",
                                    **read_sync_error_response(response),
                                }
                            )
                        for chunk in response.iter_bytes():
                            _check_cancelled(cancelled)
                            _extend(audio, chunk, MAX_AUDIO_BYTES)
                    _check_cancelled(cancelled)
                    _extend(pcm, _pcm(audio), MAX_PCM_BYTES)
        except httpx.HTTPError as error:
            _check_cancelled(cancelled)
            raise VoiceError(message("tts.piper_unavailable")) from error
        if not pcm:
            raise VoiceError(message("voice.there_is_no_text_to_speak"))
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        _check_cancelled(cancelled)
        return validate_wav(output.getvalue())
