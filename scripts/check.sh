#!/usr/bin/env bash
# Run offline documentation, type, build and integration checks from the repository root.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
python_bin="${XUPON_TEST_PYTHON:-.venv/bin/python}"

"$python_bin" scripts/check-docs.py
"$python_bin" scripts/check-architecture.py
"$python_bin" scripts/check-size.py
cargo fmt --all --check
cargo fmt --manifest-path native/audio-host/Cargo.toml --check
bash scripts/build-check.sh
cargo clippy --locked --all-targets -- -D warnings
cargo clippy --manifest-path native/audio-host/Cargo.toml --locked --all-targets -- -D warnings
"$python_bin" scripts/check-types.py
"$python_bin" scripts/run-tests.py all
