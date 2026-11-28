#!/usr/bin/env bash
# Initialize configuration, install the Python worker and prepare the terminal build.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
python3 scripts/setup-config.py

if ! command -v cargo >/dev/null 2>&1; then
    echo 'Install Rust from https://rustup.rs and reopen the terminal.' >&2
    exit 1
fi
xupon_python="$XUPON_ROOT/.venv/bin/python"
if ! "$xupon_python" -m pip --version >/dev/null 2>&1; then
    python3 -m venv "$XUPON_ROOT/.venv" || {
        echo 'On Ubuntu/Debian: sudo apt install python3-venv libportaudio2 libspeexdsp1' >&2
        exit 1
    }
fi
"$xupon_python" -m pip install -r backend/requirements.txt
"$xupon_python" -m pip install --no-deps openwakeword==0.6.0
"$xupon_python" scripts/download-models.py --output "$XUPON_ROOT/models"
"$xupon_python" -c 'import sounddevice, openwakeword' || {
    echo 'On Ubuntu/Debian, check: sudo apt install libportaudio2 libspeexdsp1' >&2
    exit 1
}
cargo build --release --locked
if command -v powershell.exe >/dev/null 2>&1; then
    bash scripts/setup-audio-host.sh
fi
echo 'Ready. Run: cargo run --release --locked'
echo 'Supply models/xupon.onnx to enable the Xupon wake word.'
