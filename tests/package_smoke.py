#!/usr/bin/env python3
"""Exercise the packaged CLI and worker outside the source tree using synthetic audio devices."""

import errno
import fcntl
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

import pyte

ROOT = Path(__file__).resolve().parents[1]
PORTAUDIO_FIXTURE = """
from types import SimpleNamespace
import time
import numpy as np
default = SimpleNamespace(device=(0, 0))
device = dict(name="FixtureMic", max_input_channels=1, default_samplerate=16000)
def query_devices(*args, **kwargs):
    return device if args or kwargs else [device]
def check_input_settings(**settings):
    pass
class InputStream:
    def __init__(self, **options):
        self.running = False
        self.callback = options["callback"]
    @property
    def active(self):
        if self.running:
            time.sleep(0.01)
            self.callback(np.zeros((320, 1), dtype=np.float32), 320, None, None)
        return self.running
    def start(self):
        self.running = True
    def abort(self):
        self.running = False
    def close(self):
        self.running = False
"""
HOST_FIXTURE = """#!/usr/bin/env python3
import json, struct, sys
ready = dict(event="ready", generation=1, input_name="FixtureMic", output_name="FixtureSpeaker",
             waiting=False, aec_ready=False, sample_rate=16000, output_sample_rate=24000)
packet = bytes([4]) + json.dumps(ready).encode()
sys.stdout.buffer.write(struct.pack("<I", len(packet)) + packet)
sys.stdout.buffer.flush()
while header := sys.stdin.buffer.read(4):
    packet = sys.stdin.buffer.read(struct.unpack("<I", header)[0])
    if packet[0] == 1 and json.loads(packet[1:])["command"] == "shutdown":
        break
"""


def interactive(args: list[str], env: dict[str, str], expected: bytes) -> None:
    """Drive the packaged executable through a pseudo-terminal and check the expected worker output."""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(env["XUPON_ROOT"])
        os.execve(args[0], args, env)
    screen = pyte.Screen(120, 32)
    terminal = pyte.ByteStream(screen)
    sent_quit = False
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if select.select([fd], [], [], 0.15)[0]:
                try:
                    data = os.read(fd, 32768)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    data = b""
                terminal.feed(data)
                if expected.decode().casefold() in "\n".join(screen.display).casefold() and not sent_quit:
                    os.write(fd, b"q")
                    sent_quit = True
            finished, status = os.waitpid(pid, os.WNOHANG)
            if finished:
                pid = 0
                if os.waitstatus_to_exitcode(status) == 0 and sent_quit:
                    return
                break
        log_path = Path(env["XUPON_ROOT"], "logs/worker.log")
        worker_log = log_path.read_text()[-1400:] if log_path.is_file() else ""
        readable = "\n".join(line.rstrip() for line in screen.display)
        raise AssertionError(f"{args[1:]} expected {expected!r}, quit={sent_quit}. {readable[-1700:]}\n{worker_log}")
    finally:
        os.close(fd)
        if pid:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


def main() -> None:
    """Run the packaged launcher against an isolated synthetic household and verify its normal startup path."""
    binary = str(Path(sys.argv[1]).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="xupon-package-") as directory:
        root = Path(directory)
        config = root / "config"
        config.mkdir()
        shutil.copy(ROOT / "config/pipeline.json", config)
        (root / "sounddevice.py").write_text(PORTAUDIO_FIXTURE)
        host = root / ".runtime/audio-host/xupon-audio-host.exe"
        host.parent.mkdir(parents=True)
        host.write_text(HOST_FIXTURE)
        host.chmod(0o755)
        env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH", "LC_ALL", "LANG") if key in os.environ}
        env.update(XUPON_ROOT=directory, HOME=directory, TERM="xterm-256color")
        interpreter = ["--python", sys.executable]
        for flags in ([], ["--pipeline", "legacy"]):
            result = subprocess.run([binary, *interpreter, "--list-devices", *flags], env=env,
                                    cwd=root, check=True, capture_output=True, timeout=20)
            assert b"FixtureMic" in result.stdout
        interactive([binary, "--demo", "--python", str(root / "missing-python")], env, b"Demo")
        for flags, indicator in (([], b"FixtureSpeaker"), (["--device", "0"], b"FixtureMic")):
            interactive([binary, *interpreter, "--no-transcription", *flags], env, indicator)
        interactive([binary, *interpreter, "--collect"], env, b"record")
        (root / ".env").write_text("XUPON_UI_LANGUAGE=pt-BR\nXUPON_SPEECH_LANGUAGE=pt-BR\n")
        interactive([binary, "--demo", "--python", str(root / "missing-python")], env, "microfone".encode())
        assert not list((root / ".runtime/worker").iterdir()), "A worker snapshot survived process shutdown"
        print("Packaged streaming, legacy, device listing, collection and bilingual demo passed.")


if __name__ == "__main__":
    main()
