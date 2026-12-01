"""Transcribe completed mono 16 kHz commands with Groq Whisper."""

import io
import wave

import httpx

from xupon.adapters.auth._bearer.credentials import api_key
from xupon.bootstrap.regional import message
from xupon.storage import configuration
from xupon.storage.provider_details import (
    ProviderFailure,
    read_sync_error_response,
    response_body,
)
from xupon.voice_interaction.capture.command import SAMPLE_RATE
from xupon.voice_interaction.speech_input.buffered import BufferedSpeech, SpeechError

URL = "https://api.groq.com/openai/v1/audio/transcriptions"
ERROR_MESSAGES = {
    401: "groq.auth",
    402: "groq.billing",
    403: "groq.auth",
    408: "groq.timeout",
    429: "groq.rate_limited",
    504: "groq.timeout",
}


class GroqSpeech(BufferedSpeech):
    """Upload one bounded WAV at the local endpoint and deliver a final transcript."""

    provider = "groq"
    model = "whisper-large-v3"
    unavailable_message = "groq.unavailable"

    def __init__(
        self,
        language: str,
        *,
        smart_turn: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Bind the language and defer network access until capture completes."""
        self._language = language
        self._transport = transport
        super().__init__(self._upload, smart_turn=smart_turn)

    def _upload(self, pcm: bytearray) -> str:
        """Send ordered PCM as WAV and retain redacted evidence for failed responses."""
        if not pcm:
            return ""
        key = api_key("groq", configuration.GROQ_API_KEY_FILE)
        if key is None:
            raise SpeechError(message("groq.auth")) from ProviderFailure(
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
                    URL,
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": ("command.wav", audio.getvalue(), "audio/wav")},
                    data={
                        "model": self.model,
                        "language": self._language,
                        "response_format": "json",
                    },
                ) as response,
            ):
                return self._transcript(response)
        except httpx.TimeoutException as error:
            raise SpeechError(message("groq.timeout")) from error

    def _transcript(self, response: httpx.Response) -> str:
        """Preserve HTTP evidence while the stream is open and accept only a text field."""
        if not response.is_success:
            reason = ERROR_MESSAGES.get(response.status_code, self.unavailable_message)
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
