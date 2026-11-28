#!/usr/bin/env bash
# Run offline documentation, type, build and integration checks from the repository root.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v cargo >/dev/null && [[ -x .runtime/rust/cargo/bin/cargo ]]; then
    export CARGO_HOME="$PWD/.runtime/rust/cargo"
    export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
fi
audio_prefix="$PWD/.runtime/audio/root/usr"
if [[ -d "$audio_prefix/lib/x86_64-linux-gnu" ]]; then
    export LD_LIBRARY_PATH="$audio_prefix/lib/x86_64-linux-gnu:$audio_prefix/lib/x86_64-linux-gnu/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export PATH="$audio_prefix/bin:$PATH"
fi
python_bin="${XUPON_TEST_PYTHON:-.venv/bin/python}"

"$python_bin" scripts/check-docs.py
cargo fmt --all --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
cargo test --manifest-path native/audio-host/Cargo.toml --locked
"$python_bin" scripts/check-size.py
"$python_bin" scripts/check-types.py
"$python_bin" scripts/test-backend.py
cargo build --locked
"$python_bin" tests/package_smoke.py "${CARGO_TARGET_DIR:-target}/debug/xupon"
