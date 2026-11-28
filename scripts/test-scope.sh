#!/usr/bin/env bash
# Load the same local Cargo and audio libraries used in CI and invoke the requested selector.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
exec "${XUPON_TEST_PYTHON:-.venv/bin/python}" scripts/run-tests.py "$@"
