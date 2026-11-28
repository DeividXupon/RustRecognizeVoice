#!/usr/bin/env bash
# Source from the checkout root to find development tools and project-local WSL audio libraries.

export PATH="$PWD/.runtime/bin:$PWD/.venv/bin:$HOME/.local/bin:$HOME/.bun/bin:$PATH"
if [[ -x .runtime/rust/cargo/bin/rustup ]]; then
    export CARGO_HOME="$PWD/.runtime/rust/cargo"
    export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
elif ! command -v cargo >/dev/null 2>&1 && [[ -x "$HOME/.cargo/bin/cargo" ]]; then
    export PATH="$HOME/.cargo/bin:$PATH"
fi

xupon_audio_lib="$XUPON_ROOT/.runtime/audio/root/usr/lib/x86_64-linux-gnu"
if [[ -d "$xupon_audio_lib" ]]; then
    export LD_LIBRARY_PATH="$xupon_audio_lib:$xupon_audio_lib/pulseaudio${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export PATH="$XUPON_ROOT/.runtime/audio/root/usr/bin:$PATH"
fi
