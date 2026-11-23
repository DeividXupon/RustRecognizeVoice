#!/usr/bin/env python3
"""Gera uma vez os presets locais. Retomar reaproveita arquivos já validados."""

import hashlib
import io
import json
from pathlib import Path
import sys
import threading
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from tts import ElevenLabsVoice, VoiceError, load_voice_config
from waiting_audio import cached_clip, fingerprint, load_settings


def main():
    import os
    os.chdir(ROOT)
    config = load_settings()
    voice = load_voice_config()
    directory = Path(config["directory"])
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    api = ElevenLabsVoice()
    for index, preset in enumerate(config["presets"], 1):
        entry = manifest.get(preset["id"])
        try:
            cached = cached_clip(directory, preset, entry, voice)
        except VoiceError:
            cached = None
        if cached:
            print(f"{index:02}/{len(config['presets'])} salvo: {preset['label']}", flush=True)
            continue
        audio = api.synthesize_preset(preset["script"], threading.Event())
        with wave.open(io.BytesIO(audio)) as reader:
            duration = reader.getnframes() / reader.getframerate()
        path = directory / (preset["id"] + ".wav")
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(audio)
        temporary.replace(path)
        manifest[preset["id"]] = {
            "label": preset["label"], "script": preset["script"],
            "voice_id": voice["voice_id"], "model": voice["model"],
            "fingerprint": fingerprint(voice, preset["script"]),
            "sha256": hashlib.sha256(audio).hexdigest(), "duration_s": round(duration, 3),
        }
        temporary = manifest_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(manifest_path)
        print(f"{index:02}/{len(config['presets'])} gerado ({duration:.2f}s): {preset['label']}", flush=True)
    print(f"Pronto: {directory.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except VoiceError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
