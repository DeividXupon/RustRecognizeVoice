#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/setup-config.py

# Dependências opcionais instaladas por setup-audio-wsl.sh, sem alterar o sistema.
xupon_audio_root="$PWD/.runtime/audio"
xupon_audio_lib="$xupon_audio_root/root/usr/lib/x86_64-linux-gnu"
if [[ -f "$xupon_audio_lib/libportaudio.so.2" ]]; then
    export LD_LIBRARY_PATH="$xupon_audio_lib:$xupon_audio_lib/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if [[ -S /mnt/wslg/PulseServer && -f "$xupon_audio_root/asound.conf" ]]; then
        export ALSA_PLUGIN_DIR="$xupon_audio_lib/alsa-lib"
        export ALSA_CONFIG_PATH="$xupon_audio_root/asound.conf"
    fi
fi

# Os backends Python são embutidos no Rust: nunca rode um binário desatualizado.
xupon_rebuild=false
for xupon_source in Cargo.toml Cargo.lock src/*.rs python/*.py; do
    if [[ ! -x target/release/xupon || "$xupon_source" -nt target/release/xupon ]]; then
        xupon_rebuild=true
        break
    fi
done
if [[ "$xupon_rebuild" == true ]]; then
    if ! command -v cargo >/dev/null 2>&1 && [[ -x .runtime/rust/cargo/bin/cargo ]]; then
        export CARGO_HOME="$PWD/.runtime/rust/cargo"
        export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
        export PATH="$CARGO_HOME/bin:$PATH"
    fi
    if ! command -v cargo >/dev/null 2>&1; then
        echo 'Compile o aplicativo com: bash scripts/setup.sh' >&2
        exit 1
    fi
    cargo build --release --locked
fi

# O host WASAPI tem seu próprio binário; só os modos que o usam precisam dele.
xupon_native=true
xupon_previous=""
for xupon_argument in "$@"; do
    case "$xupon_argument" in
        --demo|--collect|--help|-h|--version|-V|--device|--device=*) xupon_native=false ;;
        --pipeline=legacy|--playback-backend=pulse) xupon_native=false ;;
    esac
    if [[ "$xupon_previous" == --pipeline && "$xupon_argument" == legacy ]] ||
       [[ "$xupon_previous" == --playback-backend && "$xupon_argument" == pulse ]]; then
        xupon_native=false
    fi
    xupon_previous="$xupon_argument"
done
if [[ "$xupon_native" == true ]] && command -v powershell.exe >/dev/null 2>&1; then
    for xupon_source in native/audio-host/Cargo.toml native/audio-host/Cargo.lock native/audio-host/src/*.rs; do
        if [[ ! -x .runtime/audio-host/xupon-audio-host.exe || "$xupon_source" -nt .runtime/audio-host/xupon-audio-host.exe ]]; then
            bash scripts/setup-audio-host.sh
            break
        fi
    done
fi

# O modo normal captura áudio; a demonstração só é ativada com --demo explícito.
exec ./target/release/xupon "$@"
