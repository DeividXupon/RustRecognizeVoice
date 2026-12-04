"""Score a local recording using the evaluated Xupon classifier and its two extractors."""

import argparse
import wave
from pathlib import Path

import numpy as np
from openwakeword.model import Model

p = argparse.ArgumentParser(
    description="Detect Xupon in a 16 kHz, mono PCM16 WAV file."
)
p.add_argument("wav")
p.add_argument(
    "--assets", type=Path, default=Path(__file__).resolve().parents[1] / "models"
)
a = p.parse_args()
classifier = a.assets / "xupon.onnx"
if not classifier.is_file():
    classifier = (
        Path(__file__).resolve().parents[1] / "backend/xupon/assets/wake/xupon.onnx"
    )
detector = Model(
    wakeword_models=[str(classifier)],
    inference_framework="onnx",
    melspec_model_path=str(a.assets / "melspectrogram.onnx"),
    embedding_model_path=str(a.assets / "embedding_model.onnx"),
    ncpu=1,
)
threshold = 0.999622
# Warm up with the same silent context used during evaluation.
for _ in range(50):
    detector.predict(np.zeros(1280, dtype=np.int16))
with wave.open(a.wav, "rb") as audio:
    if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
        1,
        2,
        16000,
    ):
        raise ValueError("The WAV must contain 16 kHz mono PCM16 audio.")
    previous = False
    last_event = -25
    frame = 0
    while raw := audio.readframes(1280):
        samples = np.frombuffer(raw, dtype="<i2")
        samples = np.pad(samples, (0, 1280 - len(samples)))
        score = float(detector.predict(samples)["xupon"])
        above = score >= threshold
        if above and not previous and frame - last_event >= 25:
            print(f"Xupon at {(frame + 1) * 0.08:.2f}s: score={score:.8f}")
            last_event = frame
        previous = above
        frame += 1
