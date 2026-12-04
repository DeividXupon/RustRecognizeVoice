"""Load a localized, pre-generated error announcement for offline playback."""

import hashlib
import json
from pathlib import Path
from typing import TypedDict

from xupon.bootstrap.regional import message, regional
from xupon.voice_interaction.speech_output.audio import MAX_AUDIO_BYTES, validate_wav
from xupon.voice_interaction.speech_output.ports import VoiceError


class ErrorClip(TypedDict):
    """A locally available failure announcement with verified audio."""

    path: Path
    label: str
    voice_id: str
    model: str
    legacy: bool


def clip_directory(language: str) -> Path:
    """Select the regional directory for the configured system announcement."""
    base = Path("data/system-audio")
    return base if language.split("-")[0] == "pt" else base / language


def load_error_clip(
    directory: Path | None = None, *, expected_text: str | None = None
) -> ErrorClip | None:
    """Verify the cached announcement and return None if it cannot be played."""
    language = regional().speech_language
    directory = directory or clip_directory(language)
    try:
        manifest = directory / "service-error.json"
        if manifest.stat().st_size > 16_384:
            return None
        metadata = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or metadata.get("text") != (
            expected_text or message("audio.error", spoken=True)
        ):
            return None
        legacy = "version" not in metadata
        if legacy:
            if language.split("-")[0] != "pt":
                return None
        elif (
            type(metadata["version"]) is not int
            or metadata["version"] != 2
            or metadata.get("language") != language
        ):
            return None
        voice_id = metadata.get("voice_id")
        model = metadata.get("model", "")
        if (
            not isinstance(voice_id, str)
            or not voice_id.strip()
            or not isinstance(model, str)
        ):
            return None
        if legacy and not (
            voice_id.isascii() and voice_id.isalnum() and len(voice_id) <= 128
        ):
            return None
        if not legacy and not model.strip():
            return None
        digest = metadata.get("sha256")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
        ):
            return None
        path = directory / (
            "service-error.wav" if legacy else f"service-error-{digest}.wav"
        )
        with path.open("rb") as stream:
            audio = stream.read(MAX_AUDIO_BYTES + 1)
        if len(audio) > MAX_AUDIO_BYTES or digest != hashlib.sha256(audio).hexdigest():
            return None
        validate_wav(audio)
        return {
            "path": path,
            "label": message("audio.error_label"),
            "voice_id": voice_id,
            "model": model,
            "legacy": legacy,
        }
    except (OSError, ValueError, VoiceError):
        return None
