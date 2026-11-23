"""Aviso de serviço pré-gerado: funciona sem Gemini ou ElevenLabs disponíveis."""

import hashlib
import json
from pathlib import Path

TEXT = (
    "Infelizmente, algo deu errado ao enviar sua solicitação ao Xupon. "
    "Tente novamente mais tarde. Se o serviço continuar sem responder, "
    "é melhor falar com o criador."
)
VOICE_ID = "BECjFqjKpX1jVslC0trK"
DIRECTORY = Path("data/system-audio")


def load_error_clip(directory=DIRECTORY):
    from tts import VoiceError, validate_wav
    directory = Path(directory)
    try:
        metadata = json.loads((directory / "service-error.json").read_text())
        path = directory / "service-error.wav"
        audio = path.read_bytes()
        if (metadata.get("text") != TEXT or metadata.get("voice_id") != VOICE_ID
                or metadata.get("sha256") != hashlib.sha256(audio).hexdigest()):
            return None
        validate_wav(audio)
        return {"path": path, "label": "Aviso do sistema · falha no serviço"}
    except (OSError, ValueError, TypeError, AttributeError, VoiceError):
        return None
