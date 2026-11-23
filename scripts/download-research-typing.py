#!/usr/bin/env python3
"""Baixa o efeito exato da biblioteca ElevenLabs; não gera áudio nem usa créditos."""

import hashlib
import io
import json
import math
import os
from pathlib import Path
import sys
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
SOURCE_ID = "WXkdCsywkoqlYq3DC6Z0"
SOURCE_URL = f"https://api.elevenlabs.io/v1/shared-sound-generations/{SOURCE_ID}/audio"


def main():
    import requests
    from tts import validate_wav
    from waiting_audio import cached_research_loop, load_settings

    os.chdir(ROOT)
    config = load_settings()
    # Mantém o teclado original disponível mesmo quando o painel usa a mistura
    # com cantarolar; este comando não modifica o áudio da voz.
    settings = {**config["research_loop"], "enabled": True,
                "id": "research-typing", "file": "research-typing.wav"}
    folder = Path(config["directory"])
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    if cached_research_loop(folder, settings, manifest):
        print(f"Loop já disponível: {folder / settings['file']}")
        return
    try:
        import numpy as np
        import soundfile as sf
        from scipy.signal import resample_poly
    except ImportError:
        raise SystemExit("Para converter o efeito: .venv/bin/python -m pip install soundfile") from None

    # Rota pública usada pela biblioteca oficial. O painel usa somente o WAV local.
    with requests.get(SOURCE_URL, timeout=(5, 30), stream=True, allow_redirects=False) as response:
        response.raise_for_status()
        original = bytearray()
        for chunk in response.iter_content(65536):
            if len(original) + len(chunk) > 8_000_000:
                raise ValueError("O efeito ultrapassou o tamanho esperado.")
            original.extend(chunk)
    samples, rate = sf.read(io.BytesIO(original), dtype="float32", always_2d=True)
    common = math.gcd(rate, 24000)
    mono = resample_poly(samples.mean(axis=1), 24000 // common, rate // common, padtype="wrap")
    pcm = np.clip(np.rint(mono * 32767), -32768, 32767).astype("<i2")
    result = io.BytesIO()
    with wave.open(result, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(24000)
        writer.writeframes(pcm.tobytes())
    audio = validate_wav(result.getvalue())
    path = folder / settings["file"]
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(audio)
    temporary.replace(path)
    (folder / "research-typing.source.opus").write_bytes(original)
    manifest[settings["id"]] = {
        "label": "Digitação rápida durante a pesquisa",
        "source_prompt": "Rapid keyboard clacking (fast typing like a pro gamer).",
        "source_provider": "ElevenLabs Sound Effects Library",
        "source_id": SOURCE_ID, "source_url": SOURCE_URL,
        "source_sha256": hashlib.sha256(original).hexdigest(),
        "loop": True, "sha256": hashlib.sha256(audio).hexdigest(),
        "duration_s": round(len(pcm) / 24000, 3), "sample_rate": 24000, "channels": 1,
    }
    temporary = manifest_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(manifest_path)
    print(f"Loop disponível: {path} ({len(pcm) / 24000:.2f} s)")


if __name__ == "__main__":
    main()
