#!/usr/bin/env bash
# Install the Rust developer components, the staged secret scanner and Lefthook.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"
source scripts/project-tools.sh

if ! command -v rustup >/dev/null 2>&1; then
    export CARGO_HOME="$PWD/.runtime/rust/cargo"
    export RUSTUP_HOME="$PWD/.runtime/rust/rustup"
    export PATH="$CARGO_HOME/bin:$PATH"
    mkdir -p .runtime/rust
    curl -fsSL --retry 3 https://sh.rustup.rs -o .runtime/rust/rustup-init.sh
    sh .runtime/rust/rustup-init.sh -y --no-modify-path --profile minimal --default-toolchain stable
fi
if ! rustup show active-toolchain >/dev/null 2>&1; then
    rustup default stable
fi
rustup component add clippy rustfmt
cargo fetch --locked
cargo fetch --locked --manifest-path native/audio-host/Cargo.toml

xupon_gitleaks_version=8.30.1
if [[ ! -x .runtime/bin/gitleaks ]] || [[ "$(.runtime/bin/gitleaks version)" != "$xupon_gitleaks_version" ]]; then
    case "$(uname -s):$(uname -m)" in
        Linux:x86_64)
            xupon_gitleaks_target=linux_x64
            xupon_gitleaks_sha=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
            ;;
        Linux:aarch64|Linux:arm64)
            xupon_gitleaks_target=linux_arm64
            xupon_gitleaks_sha=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080
            ;;
        Darwin:x86_64)
            xupon_gitleaks_target=darwin_x64
            xupon_gitleaks_sha=dfe101a4db2255fc85120ac7f3d25e4342c3c20cf749f2c20a18081af1952709
            ;;
        Darwin:arm64)
            xupon_gitleaks_target=darwin_arm64
            xupon_gitleaks_sha=b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5
            ;;
        *)
            printf '%s\n' 'Use Linux, WSL or macOS on x86-64 or ARM64 to install the Git hooks.' >&2
            exit 1
            ;;
    esac
    mkdir -p .runtime/bin
    xupon_download_dir="$(mktemp -d "$PWD/.runtime/bin/gitleaks-install.XXXXXX")"
    trap 'rm -rf -- "$xupon_download_dir"' EXIT
    xupon_archive="gitleaks_${xupon_gitleaks_version}_${xupon_gitleaks_target}.tar.gz"
    curl -fsSL --retry 3 "https://github.com/gitleaks/gitleaks/releases/download/v$xupon_gitleaks_version/$xupon_archive" \
        -o "$xupon_download_dir/$xupon_archive"
    (
        cd -- "$xupon_download_dir"
        # Verify the pinned release before allowing its executable to enter the hook PATH.
        xupon_checksum=(shasum -a 256)
        if command -v sha256sum >/dev/null 2>&1; then
            xupon_checksum=(sha256sum)
        fi
        printf '%s  %s\n' "$xupon_gitleaks_sha" "$xupon_archive" | "${xupon_checksum[@]}" -c -
        tar -xzf "$xupon_archive" gitleaks
        chmod 755 gitleaks
    )
    mv -f -- "$xupon_download_dir/gitleaks" .runtime/bin/gitleaks
fi

# Migrate the hook path installed by the previous version of Xupon.
if [[ "$(git config --local --get core.hooksPath || true)" == .githooks ]]; then
    .venv/bin/lefthook install --reset-hooks-path
else
    .venv/bin/lefthook install
fi
bash scripts/refresh-code-indexes.sh --setup
