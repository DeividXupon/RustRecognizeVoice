#!/usr/bin/env python3
"""Download and verify the shared models. Supply the trained Xupon classifier separately."""

import argparse
import hashlib
import urllib.request
from pathlib import Path
from urllib.error import HTTPError
from uuid import uuid4

BASE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
SILERO_BASE = "https://raw.githubusercontent.com/snakers4/silero-vad/v6.2.3/"
SMART_TURN_BASE = "https://huggingface.co/pipecat-ai/smart-turn-v3/resolve/f766f81d3cfdf7737ac64aad813d91bbfd56bf93/"
URLS = {
    "silero_vad.onnx": SILERO_BASE + "src/silero_vad/data/silero_vad.onnx",
    "silero-vad.LICENSE": SILERO_BASE + "LICENSE",
    "smart-turn-v3.2-cpu.onnx": SMART_TURN_BASE + "smart-turn-v3.2-cpu.onnx",
    "smart-turn.LICENSE": "https://raw.githubusercontent.com/pipecat-ai/smart-turn/4e12f2bbef04e47c348836f57100885f6973a5ae/LICENSE",
}
HASHES = {
    "silero_vad.onnx": "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3",
    "silero-vad.LICENSE": "2e63e9a38b6e8fc0c7bc37ce174caca1862870856c6daf5697cfb785e925520b",
    "melspectrogram.onnx": "ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f",
    "embedding_model.onnx": "70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f",
    "hey_jarvis_v0.1.onnx": "94a13cfe60075b132f6a472e7e462e8123ee70861bc3fb58434a73712ee0d2cb",
    "smart-turn-v3.2-cpu.onnx": "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f",
    "smart-turn.LICENSE": "0d66364067f678c08586ebb60a16a2aed4fa081ec11057df35585759ce0e774f",
}


def checksum(path: Path) -> str:
    """Stream a local file into SHA-256 before accepting it as a shared model."""
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()


def download(url: str, temporary: Path) -> None:
    """Download a pinned asset, renewing an expired GitHub release redirect once."""
    try:
        response = urllib.request.urlopen(url, timeout=60)
    except HTTPError as error:
        if error.code != 618 or not url.startswith(BASE):
            raise
        error.close()
        # Request a fresh signed redirect from the original public release URL.
        response = urllib.request.urlopen(f"{url}?refresh={uuid4().hex}", timeout=60)
    with response, temporary.open("wb") as output:
        while data := response.read(1024 * 1024):
            output.write(data)


def main() -> None:
    """Install missing shared models and verify their expected digests before use."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("models"))
    parser.add_argument(
        "--test-model",
        action="store_true",
        help="Also download the public 'hey jarvis' classifier for a reference run.",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    names = [
        "melspectrogram.onnx",
        "embedding_model.onnx",
        "silero_vad.onnx",
        "silero-vad.LICENSE",
        "smart-turn-v3.2-cpu.onnx",
        "smart-turn.LICENSE",
    ]
    if args.test_model:
        names.append("hey_jarvis_v0.1.onnx")
    for name in names:
        target = args.output / name
        if target.is_file() and checksum(target) == HASHES[name]:
            print(f"Already verified: {target}")
            continue
        temporary = target.with_suffix(target.suffix + ".part")
        print(f"Downloading {name}…", flush=True)
        try:
            download(URLS.get(name, BASE + name), temporary)
            if checksum(temporary) != HASHES[name]:
                raise RuntimeError(f"Checksum verification failed for {name}")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    print(
        "Shared audio models are ready. Supply the trained Xupon classifier separately."
    )


if __name__ == "__main__":
    main()
