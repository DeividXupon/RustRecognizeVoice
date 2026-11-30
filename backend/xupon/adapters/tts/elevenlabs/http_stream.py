"""Stream ElevenLabs speech over HTTP when dialogue streaming cannot start."""

import re
from collections.abc import AsyncGenerator

import httpx

from xupon.adapters.tts.elevenlabs.stream_text import ReplayText, has_words
from xupon.adapters.tts.elevenlabs.voice import VoiceConfig, elevenlabs_error
from xupon.bootstrap.regional import message as localized
from xupon.storage.provider_details import ProviderFailure, read_error_response
from xupon.voice_interaction.speech_output.ports import VoiceError

TTS_STREAM_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream"


async def http_sentences(
    client: httpx.AsyncClient, replay: ReplayText, config: VoiceConfig, key: str
) -> AsyncGenerator[bytes, None]:
    """Request PCM sentence by sentence from the fallback endpoint in playback order."""
    pending = ""
    previous_ids: list[str] = []

    async def sentences() -> AsyncGenerator[str, None]:
        """Coalesce deltas into speakable sentences and flush remaining text at EOF."""
        nonlocal pending
        async for text in replay.iterate():
            pending += text
            while True:
                # Keep tags and decimal separators attached when there is no intervening
                # whitespace.
                match = re.search(r"[.!?](?=\s)(?![^\[]*\])", pending)
                if not match or not has_words(pending[: match.end()]):
                    break
                sentence, pending = pending[: match.end()], pending[match.end() :]
                yield sentence
        if has_words(pending):
            yield pending

    async for sentence in sentences():
        payload = {
            "text": f"[{config['base_direction']}] {sentence}",
            "model_id": config["model"],
            "language_code": config["language_code"],
            "voice_settings": {"stability": config["stability"]},
        }
        if previous_ids and config["model"] == "eleven_v4":
            payload["previous_request_ids"] = previous_ids[-3:]
        async with client.stream(
            "POST",
            TTS_STREAM_URL.format(voice_id=config["voice_id"]),
            params={"output_format": "pcm_24000"},
            json=payload,
            headers={"xi-api-key": key, "Accept": "application/octet-stream"},
        ) as response:
            if response.status_code != 200:
                raise VoiceError(
                    elevenlabs_error(response.status_code)
                ) from ProviderFailure(
                    {"reason": "http_error", **await read_error_response(response)}
                )
            odd_byte = b""
            received = False
            async for chunk in response.aiter_bytes():
                audio = odd_byte + chunk
                odd_byte = audio[-1:] if len(audio) % 2 else b""
                audio = audio[: len(audio) - len(odd_byte)]
                if audio:
                    received = True
                    yield audio
            if odd_byte or not received:
                raise VoiceError(
                    localized("streaming.elevenlabs_returned_an_incomplete_pcm_stream")
                )
            request_id = response.headers.get("request-id")
            if request_id:
                previous_ids.append(request_id)
