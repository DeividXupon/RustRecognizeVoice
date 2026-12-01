"""Transcribe completed mono 16 kHz commands with OpenAI."""

import httpx

from xupon.adapters.auth.openai import API
from xupon.storage.openai_settings import TRANSCRIBE_MODEL
from xupon.adapters.stt._multipart.recognizer import MultipartSpeech
from xupon.storage import configuration


class OpenAISpeech(MultipartSpeech):
    """Upload a completed utterance and report the final transcript through the capture callback."""

    provider = "openai"
    model = TRANSCRIBE_MODEL
    url = f"{API}/audio/transcriptions"

    def __init__(
        self,
        language: str,
        *,
        model: str = TRANSCRIBE_MODEL,
        smart_turn: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Bind the selected language and defer the upload until capture finishes."""
        super().__init__(
            language,
            model=model,
            key_file=configuration.OPENAI_API_KEY_FILE,
            smart_turn=smart_turn,
            transport=transport,
        )

    def _fields(self) -> dict[str, str]:
        """Use repeatable language hints with the current transcription endpoint."""
        if self.model == "gpt-transcribe" or self.model.startswith("gpt-transcribe-"):
            return {"model": self.model, "languages[]": self._language}
        return super()._fields()
