#!/usr/bin/env python3
"""Generate local humming clips and mix them with the keyboard loop."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import sys
import threading
import wave
from collections.abc import Mapping
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

CHECKOUT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
sys.path.insert(0, str(CHECKOUT / "backend"))
from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config  # noqa: E402
from xupon.storage.database import select_existing  # noqa: E402
from xupon.voice_interaction.speech_output.audio import validate_wav  # noqa: E402
from xupon.voice_interaction.speech_output.waiting_audio import (  # noqa: E402
    Preset,
    cached_clip,
    fingerprint,
    load_settings,
)

HUMS: list[Preset] = [
    {
        "id": "research-humming-01",
        "label": "Cantarolar suave",
        "script": "[humming softly with closed lips, a playful original wordless melody, no instruments] Mmm-mm-mmm... mm-mmm... mmm.",
    },
    {
        "id": "research-humming-02",
        "label": "Cantarolar distraído",
        "script": "[humming a different gentle original tune with closed lips, relaxed and distracted, no words or instruments] Mm-mmm-mm... mmm-mmm... mm-mm-mmm.",
    },
]


def save_manifest(path: Path, data: Mapping[str, object]) -> None:
    """Publish the updated clip manifest atomically beside the generated files."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def samples(audio: bytes) -> NDArray[np.float32]:
    """Validate a mono 24 kHz WAV before decoding normalized mixing samples."""
    validate_wav(audio)
    with wave.open(io.BytesIO(audio), "rb") as source:
        return (
            np.frombuffer(source.readframes(source.getnframes()), "<i2").astype(
                np.float32
            )
            / 32768
        )


def main() -> None:
    """Generate reusable humming takes and mix them with the verified keyboard loop."""
    os.chdir(ROOT)
    select_existing(ROOT)
    config = load_settings()
    voice = load_voice_config()
    folder = Path(config["directory"])
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    typing_path = folder / "research-typing.wav"
    typing = typing_path.read_bytes()
    typing_hash = hashlib.sha256(typing).hexdigest()
    if typing_hash != manifest.get("research-typing", {}).get("sha256"):
        raise ValueError(
            "Prepare the keyboard track: .venv/bin/python scripts/download-research-typing.py"
        )
    api = ElevenLabsVoice()
    takes = []
    for preset in HUMS:
        clip = cached_clip(folder, preset, manifest.get(preset["id"]), voice)
        if clip:
            audio = clip["path"].read_bytes()
        else:
            audio = api.synthesize_preset(preset["script"], threading.Event())
            path = folder / (preset["id"] + ".wav")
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
                "duration_s": round(len(samples(audio)) / 24000, 3),
            }
            save_manifest(manifest_path, manifest)
        take = samples(audio)
        # Attenuate the humming under the answer and fade each take over the continuous keyboard track.
        rms = math.sqrt(float(np.mean(take * take)))
        take *= min(1.0, 10 ** (-31 / 20) / max(rms, 1e-6))
        fade = min(6000, len(take) // 2)
        take[:fade] *= np.linspace(0, 1, fade)
        take[-fade:] *= np.linspace(1, 0, fade)
        takes.append(take)
        print(f"Ready: {preset['label']} ({len(take) / 24000:.2f} s)", flush=True)

    keyboard = samples(typing)
    cycles = max(2, math.ceil((sum(map(len, takes)) + 24000) / len(keyboard)))
    mix = np.tile(keyboard, cycles)
    offset, index = 6000, 0
    while offset < len(mix) - 6000:
        take = takes[index % len(takes)]
        if offset + len(take) > len(mix) - 6000:
            break
        mix[offset : offset + len(take)] += take
        offset += len(take) + 12000
        index += 1
    peak = float(np.max(np.abs(mix)))
    if peak > 0.95:
        mix *= 0.95 / peak
    pcm = np.rint(mix * 32767).clip(-32768, 32767).astype("<i2")
    result = io.BytesIO()
    with wave.open(result, "wb") as writer:
        writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        writer.writeframes(pcm.tobytes())
    audio = validate_wav(result.getvalue())
    path = folder / "research-typing-humming.wav"
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(audio)
    temporary.replace(path)
    manifest["research-typing-humming"] = {
        "label": "Digitando e cantarolando",
        "loop": True,
        "voice_id": voice["voice_id"],
        "model": voice["model"],
        "voice_fingerprint": fingerprint(voice, "research-humming-v1"),
        "typing_sha256": typing_hash,
        "humming_sha256": [manifest[p["id"]]["sha256"] for p in HUMS],
        "sha256": hashlib.sha256(audio).hexdigest(),
        "duration_s": round(len(mix) / 24000, 3),
        "sample_rate": 24000,
        "channels": 1,
    }
    save_manifest(manifest_path, manifest)
    print(f"Local mix ready: {path} ({len(mix) / 24000:.2f} s)")


if __name__ == "__main__":
    main()
