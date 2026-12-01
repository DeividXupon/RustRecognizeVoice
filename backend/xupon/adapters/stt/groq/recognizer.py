"""Transcribe completed mono 16 kHz commands with groq."""

import httpx

from xupon.adapters.stt._multipart.recognizer import MultipartSpeech
from xupon.storage import configuration


class GroqSpeech(MultipartSpeech):
    """Upload a completed utterance and report the final transcript through the capture callback."""

    provider = "groq"
    model = "whisper-large-v3"
    url = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(
        self,
        language: str,
        *,
        smart_turn: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Bind the selected language and defer the upload until capture finishes."""
        super().__init__(
            language,
            model="whisper-large-v3",
            key_file=configuration.GROQ_API_KEY_FILE,
            smart_turn=smart_turn,
            transport=transport,
        )
