#!/usr/bin/env bash
# Generate only the local navigation indexes enabled for this clone.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh
export PATH="$PWD/.runtime/cocoindex/bin:$PATH"

run_repomix() {
    if command -v repomix >/dev/null 2>&1; then
        repomix --compress
    elif command -v bun >/dev/null 2>&1; then
        bun x --bun repomix --compress
    else
        npx --yes repomix --compress
    fi
}

setup_cocoindex() {
    if ! command -v ccc >/dev/null 2>&1; then
        # Keep the optional embedding dependencies separate from the voice worker.
        python3 -m venv .runtime/cocoindex || return
        .runtime/cocoindex/bin/python -m pip install 'cocoindex-code[full]' || return
    fi
    if [[ ! -f .cocoindex_code/settings.yml ]]; then
        ccc init || return
    fi
    ccc index
}

if [[ "${1:-}" == --setup ]]; then
    if [[ ! "${REPOMIX:-}" =~ ^[01]?$ || ! "${COCOINDEX:-}" =~ ^[01]?$ ]]; then
        printf '%s\n' 'REPOMIX and COCOINDEX each accept 0 or 1.' >&2
        exit 2
    fi
    case "${REPOMIX:-}" in
        1) run_repomix && git config --local xupon.repomix true || exit 1 ;;
        0) git config --local xupon.repomix false ;;
    esac
    case "${COCOINDEX:-}" in
        1) setup_cocoindex && git config --local xupon.cocoindex true || exit 1 ;;
        0) git config --local xupon.cocoindex false ;;
    esac
    exit 0
fi

xupon_index_status=0
if [[ "$(git config --local --bool --get xupon.repomix || true)" == true ]]; then
    run_repomix || xupon_index_status=1
fi
if [[ "$(git config --local --bool --get xupon.cocoindex || true)" == true ]]; then
    ccc index || xupon_index_status=1
fi
if (( xupon_index_status != 0 )); then
    printf '%s\n' 'Xupon: commit saved. One or more code indexes could not be refreshed.' >&2
fi
exit "$xupon_index_status"
