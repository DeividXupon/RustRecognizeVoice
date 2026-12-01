#!/usr/bin/env bash
# Prepare the local toolchains and install the assistant using the normal setup entry point.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh

# Use the system package manager only when Linux system packages are missing.
install_system_dependencies() {
    case "$(uname -s)" in
        Darwin)
            if ! xcrun --find clang >/dev/null 2>&1; then
                echo 'Run xcode-select --install to install the macOS command-line tools, then retry.' >&2
                return 1
            fi
            ;;
        Linux)
            if command -v apt-get >/dev/null && command -v dpkg-query >/dev/null; then
                local package status
                local missing=() install=(apt-get)
                for package in build-essential ca-certificates curl git libportaudio2 libspeexdsp1 pulseaudio-utils; do
                    status="$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null || true)"
                    if [[ "$status" != 'install ok installed' ]]; then
                        missing+=("$package")
                    fi
                done
                if [[ "${#missing[@]}" -gt 0 ]]; then
                    if (( EUID != 0 )); then
                        if ! command -v sudo >/dev/null; then
                            printf 'Install these packages as an administrator: %s\n' "${missing[*]}" >&2
                            return 1
                        fi
                        install=(sudo apt-get)
                    fi
                    "${install[@]}" update
                    "${install[@]}" install -y "${missing[@]}"
                fi
            fi
            ;;
        *)
            echo 'Run make bootstrap on macOS, Linux or Ubuntu in WSL.' >&2
            return 1
            ;;
    esac

    local utility
    for utility in cc curl git; do
        if ! command -v "$utility" >/dev/null; then
            printf 'Install the system dependency %s and retry.\n' "$utility" >&2
            return 1
        fi
    done
}

# Require a Python version supported by the worker's pinned dependencies.
supported_python() {
    "$1" -c 'import ensurepip, sys, venv; sys.exit(sys.version_info[:2] not in ((3, 11), (3, 12)))' \
        >/dev/null 2>&1
}

# Keep downloaded Python and its installer in the checkout, without changing shell profiles.
resolve_python() {
    local candidate
    for candidate in "$XUPON_ROOT/.venv/bin/python" python3.12 python3.11 python3; do
        if supported_python "$candidate"; then
            command -v "$candidate"
            return
        fi
    done

    if ! command -v uv >/dev/null; then
        mkdir -p .runtime/bin || return
        curl -fsSL --retry 3 https://astral.sh/uv/install.sh -o .runtime/uv-install.sh || return
        UV_UNMANAGED_INSTALL="$PWD/.runtime/bin" sh .runtime/uv-install.sh >&2 || return
    fi
    export UV_PYTHON_INSTALL_DIR="$PWD/.runtime/python"
    uv python install --no-bin 3.12 >&2 || return
    uv python find --no-project --managed-python 3.12
}

# The locked terminal dependencies require Rust 1.88. Use the toolchain also used by the Windows host for a fresh install.
ensure_rust() {
    local version
    version="$(RUSTUP_AUTO_INSTALL=0 rustc --version 2>/dev/null || true)"
    if command -v cargo >/dev/null && [[ "$version" =~ ^rustc\ 1\.([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 88 )); then
        return
    fi

    export CARGO_HOME="$PWD/.runtime/rust/cargo"
    export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
    mkdir -p .runtime/rust
    if [[ -x "$CARGO_HOME/bin/rustup" ]]; then
        rustup toolchain install 1.100.0 --profile minimal
        rustup default 1.100.0
    else
        curl -fsSL --retry 3 https://sh.rustup.rs -o .runtime/rust/rustup-init.sh
        RUSTUP_INIT_SKIP_PATH_CHECK=yes sh .runtime/rust/rustup-init.sh \
            -y --no-modify-path --profile minimal --default-toolchain 1.100.0
    fi
}

install_system_dependencies
ensure_rust
xupon_python="$(resolve_python)"

# Preserve the old environment before creating a replacement at the path used by the launcher.
xupon_venv="$XUPON_ROOT/.venv"
if [[ -e "$xupon_venv" || -L "$xupon_venv" ]] && ! supported_python "$xupon_venv/bin/python"; then
    mkdir -p "$XUPON_ROOT/.runtime"
    xupon_backup="$(mktemp -d "$XUPON_ROOT/.runtime/venv-backup.XXXXXX")"
    mv -- "$xupon_venv" "$xupon_backup/.venv"
    printf 'Previous Python environment saved in %s\n' "$xupon_backup/.venv"
fi

mkdir -p "$XUPON_ROOT"
if [[ ! -e "$XUPON_ROOT/.env" && ! -L "$XUPON_ROOT/.env" ]]; then
    (umask 077; cp -n .env.example "$XUPON_ROOT/.env")
fi
XUPON_SETUP_PYTHON="$xupon_python" bash scripts/setup.sh
