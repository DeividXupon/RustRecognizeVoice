#!/usr/bin/env bash
# Install WSLg capture dependencies into the project-local audio runtime.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/project-paths.sh"

if [[ "$(uname -m)" != x86_64 ]] || [[ ! -S /mnt/wslg/PulseServer ]]; then
    echo 'This installer requires x86_64 WSLg with an active /mnt/wslg/PulseServer socket.' >&2
    exit 1
fi
if ! command -v apt-get >/dev/null 2>&1 || ! command -v dpkg-deb >/dev/null 2>&1; then
    echo 'This installer requires Ubuntu or Debian with apt-get and dpkg-deb.' >&2
    exit 1
fi

xupon_audio_root="$XUPON_ROOT/.runtime/audio"
mkdir -p "$xupon_audio_root/packages" "$xupon_audio_root/root"
(
    cd "$xupon_audio_root/packages"
    # Extract the packages into the local installation so this setup can run without sudo.
    apt-get download pulseaudio-utils libportaudio2 libspeexdsp1 libpulse0 libasound2-plugins libjack-jackd2-0 \
        libsndfile1 libasyncns0 libflac12t64 libogg0 libvorbis0a libvorbisenc2 \
        libopus0 libmpg123-0t64 libmp3lame0
    for xupon_package in ./*.deb; do
        dpkg-deb -x "$xupon_package" "$xupon_audio_root/root"
    done
)
# SoundDevice uses ctypes.util.find_library, which also looks for the linker name.
ln -sf libportaudio.so.2 "$xupon_audio_root/root/usr/lib/x86_64-linux-gnu/libportaudio.so"
cat > "$xupon_audio_root/asound.conf" <<'EOF'
pcm.!default {
    type pulse
    server "unix:/mnt/wslg/PulseServer"
    hint.description "WSLg microphone"
}
ctl.!default {
    type pulse
    server "unix:/mnt/wslg/PulseServer"
}
EOF

python3 scripts/setup-windows-audio.py
echo 'Local audio is ready. Run: bash scripts/run.sh --pipeline legacy'
echo 'List input devices with: bash scripts/run.sh --pipeline legacy --list-devices'
