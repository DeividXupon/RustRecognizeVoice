#!/usr/bin/env python3
"""Generate the localized service announcement using the configured TTS voice."""

import hashlib
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
sys.path.insert(0, str(CHECKOUT / "backend"))

from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config  # noqa: E402
from xupon.bootstrap.regional import message, regional  # noqa: E402
from xupon.storage.database import select_existing  # noqa: E402
from xupon.voice_interaction.speech_output.audio import validate_wav  # noqa: E402
from xupon.voice_interaction.speech_output.error_audio import (  # noqa: E402
    clip_directory,
    load_error_clip,
)
from xupon.voice_interaction.speech_output.ports import VoiceError  # noqa: E402


def write_atomic(path: Path, content: bytes) -> None:
    """Replace the destination only after a complete generated clip is available."""
    descriptor, filename = tempfile.mkstemp(dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    """Generate the selected locale's failure announcement and verify the current voice fingerprint."""
    os.chdir(ROOT)
    select_existing(ROOT)
    prefs = regional()
    directory = clip_directory(prefs.speech_language)
    cached = load_error_clip(directory)
    if cached and cached["legacy"]:
        print("The existing Portuguese announcement is ready.")
        return
    config = load_voice_config().copy()
    config.update(
        {
            "language_code": prefs.speech_code,
            "stability": 0.5,
            "base_direction": "calm, clear, friendly, natural conversational delivery",
        }
    )
    if cached and (cached["voice_id"], cached["model"]) == (
        config["voice_id"],
        config["model"],
    ):
        print("A validated announcement for the configured voice is already available.")
        return
    text = message("audio.error", spoken=True)
    audio = validate_wav(ElevenLabsVoice()._request(text, threading.Event(), config))
    directory.mkdir(parents=True, exist_ok=True)
    metadata = dict(
        version=2,
        language=prefs.speech_language,
        text=text,
        voice_id=config["voice_id"],
        model=config["model"],
        sha256=hashlib.sha256(audio).hexdigest(),
    )
    write_atomic(directory / f"service-error-{metadata['sha256']}.wav", audio)
    write_atomic(
        directory / "service-error.json",
        (json.dumps(metadata, ensure_ascii=False, indent=2) + "\n").encode(),
    )
    print(f"Service error announcement saved in {directory}")


if __name__ == "__main__":
    try:
        main()
    except VoiceError as error:
        raise SystemExit(str(error)) from None
