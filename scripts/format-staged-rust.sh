#!/usr/bin/env bash
# Check only staged Rust paths, without traversing unrelated module children.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
exec rustfmt --edition 2024 --config skip_children=true --check "$@"
