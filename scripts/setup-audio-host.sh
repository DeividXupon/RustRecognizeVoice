#!/usr/bin/env bash
# Build the Windows process from x86_64 Ubuntu/WSL without administrator access.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
case "${1:-}" in
    --build-only|'') ;;
    *) printf '%s\n' 'Usage: bash scripts/setup-audio-host.sh [--build-only]' >&2; exit 2 ;;
esac
audio_project_root="$PWD"
audio_runtime="$XUPON_ROOT/.runtime/audio-host"
audio_toolchain="$audio_runtime/toolchain"
[[ "$(uname -m)" == x86_64 ]] || { echo 'This build requires x86_64 WSL.' >&2; exit 1; }
for utility in curl dpkg-deb sha256sum; do
    command -v "$utility" >/dev/null || { echo "Missing dependency: $utility" >&2; exit 1; }
done
mkdir -p "$audio_toolchain/debs" "$audio_toolchain/root"
if [[ -x "$audio_project_root/.runtime/rust/cargo/bin/rustup" ]]; then
    export CARGO_HOME="$audio_project_root/.runtime/rust/cargo"
    export RUSTUP_HOME="$audio_project_root/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
fi
if ! command -v rustup >/dev/null; then
    export CARGO_HOME="$audio_project_root/.runtime/rust/cargo"
    export RUSTUP_HOME="$audio_project_root/.runtime/rust/rustup"
    mkdir -p "$CARGO_HOME"
    curl --fail --location --retry 3 https://sh.rustup.rs -o "$audio_runtime/rustup-init.sh"
    sh "$audio_runtime/rustup-init.sh" -y --no-modify-path --profile minimal --default-toolchain 1.100.0
    export PATH="$CARGO_HOME/bin:$PATH"
fi
# Reuse an existing toolchain only when its compiler is exactly the pinned version.
if [[ "$(rustc --version | cut -d ' ' -f 2)" != 1.100.0 ]]; then
    rustup toolchain install 1.100.0 --profile minimal
    export RUSTUP_TOOLCHAIN=1.100.0
fi
rustup target add x86_64-pc-windows-gnu
while read -r checksum package; do
    case "$package" in
        binutils-*) pool=b/binutils-mingw-w64 ;;
        gcc-*) pool=g/gcc-mingw-w64 ;;
        mingw-*) pool=m/mingw-w64 ;;
        *) echo "Unexpected package: $package" >&2; exit 1 ;;
    esac
    artifact="$audio_toolchain/debs/$package"
    if ! printf '%s  %s\n' "$checksum" "$artifact" | sha256sum --check --status; then
        curl --fail --location --retry 3 "https://archive.ubuntu.com/ubuntu/pool/universe/$pool/$package" -o "$artifact.part"
        printf '%s  %s\n' "$checksum" "$artifact.part" | sha256sum --check --status
        mv "$artifact.part" "$artifact"
    fi
    dpkg-deb -x "$artifact" "$audio_toolchain/root"
done < native/audio-host/toolchain-debs.sha256
export PATH="$audio_toolchain/root/usr/bin:$PATH"
export CARGO_TARGET_X86_64_PC_WINDOWS_GNU_LINKER="$audio_toolchain/root/usr/bin/x86_64-w64-mingw32-gcc-posix"
cargo build --manifest-path native/audio-host/Cargo.toml --target-dir native/audio-host/target --target x86_64-pc-windows-gnu --release --locked
if [[ "${1:-}" == --build-only ]]; then
    exit 0
fi
install -m 755 native/audio-host/target/x86_64-pc-windows-gnu/release/xupon-audio-host.exe "$audio_runtime/xupon-audio-host.next.exe"
mv -f "$audio_runtime/xupon-audio-host.next.exe" "$audio_runtime/xupon-audio-host.exe"
mkdir -p "$audio_runtime/licenses"
cp native/audio-host/licenses/* "$audio_runtime/licenses/"
sha256sum "$audio_runtime/xupon-audio-host.exe" > "$audio_runtime/build.sha256"
echo "Windows audio host ready: $audio_runtime/xupon-audio-host.exe"
