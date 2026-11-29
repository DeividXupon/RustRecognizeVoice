"""Resolve the ElevenLabs secret used by recognition, synthesis and speaker identification."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.storage.configuration import profile as stored_profile
from xupon.voice_interaction.speech_output.ports import VoiceError


def validate_api_key(key: str) -> str:
    """Reject empty, oversized or whitespace-bearing keys before building provider headers."""
    key = key.strip()
    if (
        not 8 <= len(key) <= 4096
        or any(char.isspace() for char in key)
        or not key.isascii()
    ):
        raise VoiceError(localized("credentials.invalid_elevenlabs_key_run_venv_bin"))
    return key


def load_api_key(config: Mapping[str, object]) -> str:
    """Resolve the environment override or configured key file without exposing the credential in errors."""
    if "ELEVENLABS_API_KEY" in os.environ:
        return validate_api_key(os.environ["ELEVENLABS_API_KEY"])
    try:
        path = os.environ.get("ELEVENLABS_API_KEY_FILE") or config.get("api_key_file")
        if not isinstance(path, str) or not path.strip():
            raise VoiceError("Configure the ElevenLabs API key or its credential file")
        with Path(path).expanduser().open() as source:
            return validate_api_key(source.read(4097))
    except (OSError, UnicodeError) as error:
        raise VoiceError(
            localized("credentials.configure_an_elevenlabs_key_with_venv")
        ) from error


def credential_location() -> dict[str, str]:
    """Read the credential location for speech services sharing the ElevenLabs account."""
    override = os.environ.get("ELEVENLABS_API_KEY_FILE")
    if override:
        return {"api_key_file": override}
    if "ELEVENLABS_API_KEY" in os.environ:
        return {}
    try:
        record = stored_profile("tts")
        if record is None:
            record = json.loads(Path("config/tts.json").read_text())
        path = record["api_key_file"]
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Invalid ElevenLabs credential file")
        return {"api_key_file": path}
    except (KeyError, TypeError, ValueError, OSError):
        return {"api_key_file": "~/.config/xupon/elevenlabs-api-key"}
