#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "$(uname -m)" != x86_64 ]] || [[ ! -S /mnt/wslg/PulseServer ]]; then
    echo 'Este instalador local requer WSLg em x86_64 com /mnt/wslg/PulseServer disponível.' >&2
    exit 1
fi
if ! command -v apt-get >/dev/null 2>&1 || ! command -v dpkg-deb >/dev/null 2>&1; then
    echo 'Este instalador requer Ubuntu/Debian com apt-get e dpkg-deb.' >&2
    exit 1
fi

xupon_audio_root="$PWD/.runtime/audio"
mkdir -p "$xupon_audio_root/packages" "$xupon_audio_root/root"
(
    cd "$xupon_audio_root/packages"
    # Somente download e extração no projeto: não usa sudo nem instala globalmente.
    apt-get download pulseaudio-utils libportaudio2 libspeexdsp1 libpulse0 libasound2-plugins libjack-jackd2-0 \
        libsndfile1 libasyncns0 libflac12t64 libogg0 libvorbis0a libvorbisenc2 \
        libopus0 libmpg123-0t64 libmp3lame0
    for xupon_package in ./*.deb; do
        dpkg-deb -x "$xupon_package" "$xupon_audio_root/root"
    done
)
# ctypes.util.find_library usado pelo SoundDevice também procura o nome de link.
ln -sf libportaudio.so.2 "$xupon_audio_root/root/usr/lib/x86_64-linux-gnu/libportaudio.so"
cat > "$xupon_audio_root/asound.conf" <<'EOF'
pcm.!default {
    type pulse
    server "unix:/mnt/wslg/PulseServer"
    hint.description "Microfone WSLg"
}
ctl.!default {
    type pulse
    server "unix:/mnt/wslg/PulseServer"
}
EOF

python3 scripts/setup-windows-audio.py
echo 'Áudio local preparado. Execute: bash scripts/run.sh'
echo 'Para listar entradas: bash scripts/run.sh --list-devices'
