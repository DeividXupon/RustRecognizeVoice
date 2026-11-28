#!/usr/bin/env bash
# Sourced before changing directory so relative installation overrides retain their meaning.
xupon_invocation_dir="$PWD"
xupon_checkout="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export XUPON_ROOT="${XUPON_ROOT:-$xupon_checkout}"
if [[ "$XUPON_ROOT" != /* ]]; then
    XUPON_ROOT="$xupon_invocation_dir/$XUPON_ROOT"
fi
cd -- "$xupon_checkout"
