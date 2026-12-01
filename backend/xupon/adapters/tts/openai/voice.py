"""Stream 24 kHz mono PCM from OpenAI or assemble a complete WAV for legacy playback."""

import asyncio
import io
import wave
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing
from threading import Event

import httpx

from xupon.adapters.auth.openai import API, headers
from xupon.adapters.tts.openai.delivery import DirectedSpeech, Passage, directed_stream
from xupon.bootstrap.regional import message
from xupon.storage.openai_settings import VOICE
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    read_sync_error_response,
)
from xupon.storage.spans import measure
from xupon.voice_interaction.speech_output.audio import validate_wav
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError
from xupon.voice_interaction.speech_output.reactions import prepare_speech

RATE = 24000
PCM_LIMIT = RATE * 2 * 240  # Same four-minute playback limit as the WAV validator.
URL = f"{API}/audio/speech"


def _audio_response(response: httpx.Response) -> bool:
    """Accept the requested raw PCM media type or its generic binary equivalent."""
    media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    return response.is_success and media in ("audio/pcm", "application/octet-stream")


class OpenAIVoice:
    """Use the configured OpenAI voice for streaming and batch synthesis."""

    provider = "openai"

    def __init__(self, model: str = "gpt-4o-mini-tts", voice: str = VOICE) -> None:
        """Bind the model and voice independently of the other speech providers."""
        self.model = model
        self.voice = voice

    def _payload(self, passage: Passage) -> dict[str, str]:
        """Request raw little-endian PCM at the provider's native 24 kHz."""
        payload = {
            "input": passage.text,
            "model": self.model,
            "voice": self.voice,
            "response_format": "pcm",
        }

        if passage.instructions and self.model not in ("tts-1", "tts-1-hd"):
            payload["instructions"] = passage.instructions
        return payload

    async def stream(
        self, text_iterator: AsyncIterable[str]
    ) -> AsyncGenerator[bytes, None]:
        """Stream whole samples under backpressure and discard future sentences on interruption."""
        total = 0
        try:
            async with (
                httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client,
                aclosing(directed_stream(text_iterator)) as segments,
            ):
                async for segment in segments:
                    async with (
                        asyncio.timeout(45),
                        client.stream(
                            "POST",
                            URL,
                            json=self._payload(segment),
                            headers=headers(VoiceError),
                        ) as response,
                    ):
                        if not _audio_response(response):
                            raise VoiceError(
                                message("openai.unavailable")
                            ) from ProviderFailure(
                                {
                                    "reason": "invalid_audio_response",
                                    **await read_error_response(response),
                                }
                            )
                        tail = b""
                        received = 0
                        async for chunk in response.aiter_bytes():
                            received += len(chunk)
                            total += len(chunk)
                            if total > PCM_LIMIT:
                                raise VoiceError(
                                    message(
                                        "audio.the_speech_service_returned_invalid_audio"
                                    )
                                )
                            data = tail + chunk
                            end = len(data) - len(data) % 2
                            tail = data[end:]
                            if end:
                                yield data[:end]
                        if tail or not received:
                            raise VoiceError(
                                message(
                                    "audio.the_speech_service_returned_invalid_audio"
                                )
                            ) from ProviderFailure({"reason": "incomplete_pcm"})
        except (httpx.HTTPError, TimeoutError) as error:
            raise VoiceError(message("openai.unavailable")) from error

    @measure("openai", "tts")
    def synthesize(self, text: str, cancelled: Event) -> bytes:
        """Collect whole PCM samples before publishing a validated WAV to the legacy player."""
        if cancelled.is_set():
            raise Cancelled()
        _, speech = prepare_speech(text)
        pcm = bytearray()
        try:
            with httpx.Client(timeout=httpx.Timeout(30, connect=5)) as client:
                for segment in DirectedSpeech().feed(speech, final=True):
                    if cancelled.is_set():
                        raise Cancelled()
                    with client.stream(
                        "POST",
                        URL,
                        json=self._payload(segment),
                        headers=headers(VoiceError),
                    ) as response:
                        if not _audio_response(response):
                            raise VoiceError(
                                message("openai.unavailable")
                            ) from ProviderFailure(
                                {
                                    "reason": "invalid_audio_response",
                                    **read_sync_error_response(response),
                                }
                            )
                        start = len(pcm)
                        for chunk in response.iter_bytes():
                            if cancelled.is_set():
                                raise Cancelled()
                            if len(pcm) + len(chunk) > PCM_LIMIT:
                                raise VoiceError(
                                    message(
                                        "audio.the_speech_service_returned_invalid_audio"
                                    )
                                )
                            pcm.extend(chunk)
                        if len(pcm) == start or len(pcm) % 2:
                            raise VoiceError(
                                message(
                                    "audio.the_speech_service_returned_invalid_audio"
                                )
                            ) from ProviderFailure({"reason": "incomplete_pcm"})
        except httpx.HTTPError as error:
            if cancelled.is_set():
                raise Cancelled() from error
            raise VoiceError(message("openai.unavailable")) from error
        if cancelled.is_set():
            raise Cancelled()
        if not pcm:
            raise VoiceError(message("voice.there_is_no_text_to_speak"))
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        return validate_wav(output.getvalue())

    async def aclose(self) -> None:
        """Each stream closes its own client on completion or cancellation."""
