"""Transcribe completed mono 16 kHz commands with bearer-authenticated multipart transcription endpoints."""

import io
import wave
from pathlib import Path

import httpx

from xupon.adapters.auth._bearer.credentials import api_key
from xupon.bootstrap.regional import message
from xupon.storage.provider_details import (
    ProviderFailure,
    read_sync_error_response,
    response_body,
)
from xupon.voice_interaction.capture.command import SAMPLE_RATE
from xupon.voice_interaction.speech_input.buffered import BufferedSpeech, SpeechError

ERROR_MESSAGES = {
    401: "auth",
    402: "billing",
    403: "auth",
    408: "timeout",
    429: "rate_limited",
    504: "timeout",
}


class MultipartSpeech(BufferedSpeech):
    """Upload one bounded WAV at the local endpoint and deliver a final transcript."""

    url: str

    def __init__(
        self,
        language: str,
        *,
        key_file: Path,
        model: str,
        smart_turn: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Bind the language and defer network access until capture completes."""
        self.model = model
        self._key_file = key_file
        self.unavailable_message = f"{self.provider}.unavailable"
        self._language = language
        self._transport = transport
        super().__init__(self._upload, smart_turn=smart_turn)

    def _fields(self) -> dict[str, str]:
        """Specify the model, audio language and JSON transcription response."""
        return {
            "model": self.model,
            "language": self._language,
            "response_format": "json",
        }

    def _upload(self, pcm: bytearray) -> str:
        """Send ordered PCM as WAV and retain redacted evidence for failed responses."""
        if not pcm:
            return ""
        key = api_key(self.provider, self._key_file)
        if key is None:
            raise SpeechError(message(f"{self.provider}.auth")) from ProviderFailure(
                {"reason": "missing_key"}
            )

        audio = io.BytesIO()
        with wave.open(audio, "wb") as writer:
            writer.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            writer.writeframes(pcm)
        # Leave room within the capture pipeline's 10-second final-result window.
        try:
            with (
                httpx.Client(
                    transport=self._transport, timeout=httpx.Timeout(8, connect=3)
                ) as client,
                client.stream(
                    "POST",
                    self.url,
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": ("command.wav", audio.getvalue(), "audio/wav")},
                    data=self._fields(),
                ) as response,
            ):
                return self._transcript(response)
        except httpx.TimeoutException as error:
            raise SpeechError(message(f"{self.provider}.timeout")) from error

    def _transcript(self, response: httpx.Response) -> str:
        """Preserve HTTP evidence while the stream is open and accept only a text field."""
        if not response.is_success:
            reason = f"{self.provider}.{ERROR_MESSAGES.get(response.status_code, 'unavailable')}"
            raise SpeechError(message(reason)) from ProviderFailure(
                {"reason": "http_error", **read_sync_error_response(response)}
            )
        raw = response.read()
        try:
            payload: object = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or not isinstance(
            text := payload.get("text"), str
        ):
            raise SpeechError(message(self.unavailable_message)) from ProviderFailure(
                {"reason": "invalid_transcript", **response_body(response, raw)}
            )
        return text
