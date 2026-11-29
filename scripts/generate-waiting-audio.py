#!/usr/bin/env python3
"""Generate the configured speech presets, reusing previously validated audio."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import threading
import wave
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
sys.path.insert(0, str(CHECKOUT / "backend"))

from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config  # noqa: E402
from xupon.storage.database import select_existing  # noqa: E402
from xupon.voice_interaction.speech_output.ports import VoiceError  # noqa: E402
from xupon.voice_interaction.speech_output.waiting_audio import (  # noqa: E402
    cached_clip,
    fingerprint,
    load_settings,
)


def main() -> None:
    """Render missing or stale waiting presets and update the manifest after validating each WAV."""
    os.chdir(ROOT)
    select_existing(ROOT)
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
            print(
                f"{index:02}/{len(config['presets'])} cached: {preset['label']}",
                flush=True,
            )
            continue
        audio = api.synthesize_preset(preset["script"], threading.Event())
        with wave.open(io.BytesIO(audio)) as reader:
            duration = reader.getnframes() / reader.getframerate()
        path = directory / (preset["id"] + ".wav")
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(audio)
        temporary.replace(path)
        manifest[preset["id"]] = {
            "label": preset["label"],
            "script": preset["script"],
            "voice_id": voice["voice_id"],
            "model": voice["model"],
            "fingerprint": fingerprint(voice, preset["script"]),
            "sha256": hashlib.sha256(audio).hexdigest(),
            "duration_s": round(duration, 3),
        }
        temporary = manifest_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(manifest_path)
        print(
            f"{index:02}/{len(config['presets'])} generated ({duration:.2f}s): {preset['label']}",
            flush=True,
        )
    print(f"Ready: {directory.resolve()}")


if __name__ == "__main__":
    try:
        main()
    except VoiceError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
