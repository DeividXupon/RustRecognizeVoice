#!/usr/bin/env bash
# Initialize configuration, install the Python worker and prepare the terminal build.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
xupon_development=false
case "${1:-}" in
    --dev) xupon_development=true ;;
    '') ;;
    *) printf '%s\n' 'Usage: bash scripts/setup.sh [--dev]' >&2; exit 2 ;;
esac
xupon_base_python="${XUPON_SETUP_PYTHON:-python3}"
"$xupon_base_python" scripts/setup-config.py

if [[ "$xupon_development" == false ]] && ! command -v cargo >/dev/null 2>&1; then
    echo 'Install Rust from https://rustup.rs and reopen the terminal.' >&2
    exit 1
fi
xupon_python="$XUPON_ROOT/.venv/bin/python"
if [[ "$xupon_development" == true ]]; then
    # Lefthook and the test runner resolve the development environment from the checkout.
    xupon_python="$xupon_checkout/.venv/bin/python"
fi
if ! "$xupon_python" -m pip --version >/dev/null 2>&1; then
    "$xupon_base_python" -m venv "${xupon_python%/bin/python}" || {
        echo 'On Ubuntu/Debian: sudo apt install python3-venv libportaudio2 libspeexdsp1' >&2
        exit 1
    }
fi
xupon_requirements=(-r backend/requirements.txt)
if [[ "$xupon_development" == true ]]; then
    xupon_requirements+=(-r backend/requirements-dev.txt)
fi
"$xupon_python" -m pip install "${xupon_requirements[@]}"
"$xupon_python" -m pip install --no-deps openwakeword==0.6.0
"$xupon_python" scripts/setup-searxng.py

if [[ "$xupon_development" == true ]]; then
    # Unit tests use public fixtures from the checkout's models directory.
    "$xupon_python" scripts/download-models.py --output "$xupon_checkout/models" --test-model
    bash scripts/setup-development.sh
    exit 0
fi
"$xupon_python" scripts/download-models.py --output "$XUPON_ROOT/models"
"$xupon_python" -c 'import sounddevice, openwakeword' || {
    echo 'On Ubuntu/Debian, check: sudo apt install libportaudio2 libspeexdsp1' >&2
    exit 1
}
cargo build --release --locked
if command -v powershell.exe >/dev/null 2>&1; then
    bash scripts/setup-audio-host.sh
fi
echo 'Start Xupon with make dev for the voice dashboard and chat, or make run for the eyes view'
echo 'Choose a classifier in Setup → Wake word on the web dashboard.'
