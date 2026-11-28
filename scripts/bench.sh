#!/usr/bin/env bash
# Use a fresh delegated scope to keep the sampler and the application in separate cgroups.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
python_bin="${XUPON_TEST_PYTHON:-.venv/bin/python}"
if [[ "$1" == run ]] && command -v systemd-run >/dev/null && systemctl --user show-environment >/dev/null 2>&1; then
    unit="xupon-bench-$(cat /proc/sys/kernel/random/uuid)"
    exec systemd-run --user --quiet --scope --unit="$unit" -p Delegate=yes -p MemoryAccounting=yes -p CPUAccounting=yes \
        -- "$python_bin" scripts/bench.py "$@" --scope "$unit.scope"
fi
exec "$python_bin" scripts/bench.py "$@"
