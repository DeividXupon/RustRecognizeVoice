#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/setup-config.py

if ! command -v cargo >/dev/null 2>&1; then
    echo 'Rust não encontrado. Instale com https://rustup.rs e reabra o terminal.' >&2
    exit 1
fi
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
    python3 -m venv .venv || {
        echo 'No Ubuntu/Debian: sudo apt install python3-venv libportaudio2 libspeexdsp1' >&2
        exit 1
    }
fi
.venv/bin/python -m pip install -r python/requirements.txt
.venv/bin/python -m pip install --no-deps openwakeword==0.6.0
.venv/bin/python scripts/download-models.py
.venv/bin/python -c 'import sounddevice, openwakeword' || {
    echo 'No Ubuntu/Debian, confira: sudo apt install libportaudio2 libspeexdsp1' >&2
    exit 1
}
cargo build --release --locked
if command -v powershell.exe >/dev/null 2>&1; then
    bash scripts/setup-audio-host.sh
fi
echo 'Pronto. Execute: cargo run --release --locked'
echo 'Sem models/xupon.onnx, o aplicativo monitora o áudio e informa que falta o modelo.'
