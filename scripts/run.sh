#!/usr/bin/env bash
# Resolve local runtime paths and start the requested terminal or preview mode.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
xupon_preview=false
xupon_search_allowed=true
for xupon_argument in "$@"; do
    case "$xupon_argument" in
        --demo) xupon_preview=true ;;
        --no-answer|--no-transcription|--list-devices|--help|-h|--version|-V) xupon_search_allowed=false ;;
    esac
done
if [[ "$xupon_preview" == false ]]; then
    xupon_python="$XUPON_ROOT/.venv/bin/python"
    if [[ ! -x "$xupon_python" ]]; then
        xupon_python=python3
    fi
    "$xupon_python" scripts/setup-config.py
    if [[ "$xupon_search_allowed" == true ]]; then
        "$xupon_python" scripts/setup-searxng.py --if-enabled || echo 'Managed SearXNG could not be installed. Run setup to retry.' >&2
    fi
fi

# Optional libraries installed by setup-audio-wsl.sh.
xupon_audio_root="$XUPON_ROOT/.runtime/audio"
xupon_audio_lib="$xupon_audio_root/root/usr/lib/x86_64-linux-gnu"
if [[ -f "$xupon_audio_lib/libportaudio.so.2" ]]; then
    export LD_LIBRARY_PATH="$xupon_audio_lib:$xupon_audio_lib/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if [[ -S /mnt/wslg/PulseServer && -f "$xupon_audio_root/asound.conf" ]]; then
        export ALSA_PLUGIN_DIR="$xupon_audio_lib/alsa-lib"
        export ALSA_CONFIG_PATH="$xupon_audio_root/asound.conf"
    fi
fi

# Cargo tracks the nested backend sources and resources embedded by build.rs.
if [[ -x .runtime/rust/cargo/bin/cargo ]]; then
    export CARGO_HOME="$PWD/.runtime/rust/cargo"
    export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
fi
if ! command -v cargo >/dev/null 2>&1; then
    echo 'Install Rust and run bash scripts/setup.sh first.' >&2
    exit 1
fi
cargo build --release --locked

# The WASAPI host is built separately for modes that use it.
xupon_audio_requested=false
xupon_native=true
xupon_pipeline=auto
xupon_previous=""
for xupon_argument in "$@"; do
    case "$xupon_argument" in
        --demo|--help|-h|--version|-V|--device|--device=*) xupon_native=false ;;
        --pipeline=legacy|--playback-backend=pulse) xupon_native=false ;;
    esac
    if [[ "$xupon_argument" == --pipeline=* ]]; then
        xupon_pipeline="${xupon_argument#*=}"
    elif [[ "$xupon_previous" == --pipeline ]]; then
        xupon_pipeline="$xupon_argument"
    fi
    # Match the explicit audio options in the terminal CLI. Generic overrides keep keyboard mode.
    case "${xupon_argument%%=*}" in
        --audio|--model|--word|--threshold|--confirm-frames|--cooldown-ms|--no-transcription|--no-answer|--no-voice|--list-devices|--eyes|--raw-audio|--denoise|--playback-backend|--pipeline)
            xupon_audio_requested=true ;;
    esac
    if [[ "$xupon_previous" == --pipeline && "$xupon_argument" == legacy ]] ||
       [[ "$xupon_previous" == --playback-backend && "$xupon_argument" == pulse ]]; then
        xupon_native=false
    fi
    xupon_previous="$xupon_argument"
done
if [[ "$xupon_audio_requested" == true && "$xupon_native" == true && "$(uname -s)" == Linux && "$(uname -r)" == *[Mm]icrosoft* ]] && command -v powershell.exe >/dev/null 2>&1; then
    for xupon_source in native/audio-host/Cargo.toml native/audio-host/Cargo.lock native/audio-host/src/*.rs; do
        if [[ ! -x "$XUPON_ROOT/.runtime/audio-host/xupon-audio-host.exe" || "$xupon_source" -nt "$XUPON_ROOT/.runtime/audio-host/xupon-audio-host.exe" ]]; then
            if ! bash scripts/setup-audio-host.sh; then
                if [[ "$xupon_pipeline" == streaming ]]; then
                    exit 1
                fi
                echo 'The automatic audio selection can continue without the Windows host.' >&2
            fi
            break
        fi
    done
fi

xupon_target="${CARGO_TARGET_DIR:-target}"
if [[ "$xupon_target" != /* ]]; then
    xupon_target="$xupon_checkout/$xupon_target"
fi
cd -- "$xupon_invocation_dir"
exec "$xupon_target/release/xupon" "$@"
