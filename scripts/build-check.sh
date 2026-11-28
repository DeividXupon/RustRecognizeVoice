#!/usr/bin/env bash
# Compile the Python worker and build both Rust executables with their locked dependencies.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
python_bin="${XUPON_TEST_PYTHON:-.venv/bin/python}"

"$python_bin" -m compileall -q -f backend/xupon scripts
cargo build --locked --workspace
cargo build --locked --manifest-path native/audio-host/Cargo.toml
if [[ "$(uname -m)" == x86_64 ]] && command -v powershell.exe >/dev/null 2>&1; then
    bash scripts/setup-audio-host.sh --build-only
fi
