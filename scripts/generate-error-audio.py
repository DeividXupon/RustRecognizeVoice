#!/usr/bin/env python3
"""Gera uma única vez o aviso, com outra voz masculina jovem em pt-BR."""
import hashlib
import json
import os
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from error_audio import DIRECTORY, TEXT, VOICE_ID, load_error_clip
from tts import ElevenLabsVoice, VoiceError, load_voice_config


def main():
    os.chdir(ROOT)
    if load_error_clip():
        print("Aviso de erro já gerado e validado.")
        return
    config = dict(load_voice_config(), voice_id=VOICE_ID, language_code="pt", stability=0.5,
                  base_direction="calm, clear, friendly, natural conversational delivery")
    audio = ElevenLabsVoice()._request(TEXT, threading.Event(), config)
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    path = DIRECTORY / "service-error.wav"
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(audio)
    temporary.replace(path)
    metadata = dict(text=TEXT, voice_id=VOICE_ID, model=config["model"],
                    sha256=hashlib.sha256(audio).hexdigest())
    path = DIRECTORY / "service-error.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)
    print("Aviso masculino jovem salvo em data/system-audio/service-error.wav")


if __name__ == "__main__":
    try:
        main()
    except VoiceError as error:
        raise SystemExit(str(error)) from None
