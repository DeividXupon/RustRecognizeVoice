"""Aviso de duas notas, pré-carregado e reproduzido fora do loop do microfone."""

import base64
import io
import math
import os
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import threading
import time
import wave

INTERVAL_S = 3.5


def chime_pcm(rate=44_100):
    samples = []
    for index in range(round(rate * 0.24)):
        t = index / rate
        value = 0.0
        for frequency, start, duration in ((660, 0.0, 0.13), (880, 0.08, 0.16)):
            local = t - start
            if 0 <= local < duration:
                envelope = min(1, local / 0.008, (duration - local) / 0.015)
                value += 0.25 * envelope * math.exp(-3 * local / duration) * math.sin(2 * math.pi * frequency * local)
        samples.append(round(32767 * value))
    return struct.pack(f"<{len(samples)}h", *samples)


def chime_wav():
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 44_100, 0, "NONE", "not compressed"))
        wav.writeframes(chime_pcm())
    return output.getvalue()


WINDOWS_CHIME = r"""
$ErrorActionPreference = 'Stop'
$player = $null
$stream = $null
function Reply($message) { [Console]::Out.WriteLine($message); [Console]::Out.Flush() }
try {
    $data = [Convert]::FromBase64String([Console]::In.ReadLine())
    $stream = [IO.MemoryStream]::new($data, $false)
    $player = [System.Media.SoundPlayer]::new($stream)
    $player.Load()
    Reply 'ready'
    while ($null -ne ($line = [Console]::In.ReadLine())) {
        if ($line -eq 'play') { $player.PlaySync(); Reply 'played' }
    }
} catch { Reply 'error'; exit 1 }
finally {
    if ($null -ne $player) { $player.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
"""


class WindowsChime:
    def __init__(self):
        executable = shutil.which("powershell.exe")
        if not executable:
            raise RuntimeError("PowerShell do Windows indisponível para o aviso sonoro.")
        encoded = base64.b64encode(WINDOWS_CHIME.encode("utf-16le")).decode("ascii")
        self.messages = queue.Queue()
        self.process = subprocess.Popen(
            [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1,
        )

        def read():
            try:
                for line in self.process.stdout:
                    self.messages.put(line.strip())
            finally:
                self.messages.put("closed")

        self.reader = threading.Thread(target=read, name="chime-replies", daemon=True)
        self.reader.start()

    def receive(self, expected, timeout):
        try:
            message = self.messages.get(timeout=timeout)
        except queue.Empty as error:
            raise RuntimeError("A saída do aviso sonoro não respondeu.") from error
        if message != expected:
            raise RuntimeError("Não foi possível reproduzir o aviso na saída do Windows.")

    def prepare(self):
        self.process.stdin.write(base64.b64encode(chime_wav()).decode("ascii") + "\n")
        self.process.stdin.flush()
        self.receive("ready", 10)

    def play(self):
        self.process.stdin.write("play\n")
        self.process.stdin.flush()
        self.receive("played", 3)

    def close(self):
        self.cancel()
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.reader.join(timeout=1)
        self.process.stdin.close()
        self.process.stdout.close()

    def cancel(self):
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                pass


class LocalChime:
    def __init__(self):
        import sounddevice as sd

        rate = int(sd.query_devices(kind="output")["default_samplerate"])
        self.pcm = chime_pcm(rate)
        self.output = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", latency=0.1)

    def prepare(self):
        pass

    def play(self):
        self.output.start()
        try:
            self.output.write(self.pcm)
        finally:
            self.output.stop()

    def close(self):
        self.output.close()


def default_backend():
    release = Path("/proc/sys/kernel/osrelease")
    windows = os.name == "nt" or (release.is_file() and "microsoft" in release.read_text().lower())
    return WindowsChime() if windows else LocalChime()


class NotificationSound:
    def __init__(self, backend_factory=default_backend, clock=time.monotonic):
        self.clock = clock
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.busy = threading.Event()
        self.requests = queue.Queue(maxsize=1)
        self.errors = queue.Queue()
        self.played = queue.Queue()
        self.backend = None
        self.last_played = None

        def run():
            try:
                self.backend = backend_factory()
                if self.stopped.is_set():
                    return
                self.backend.prepare()
                self.ready.set()
                while not self.stopped.is_set():
                    try:
                        requested, context = self.requests.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    try:
                        now = self.clock()
                        if (self.stopped.is_set() or now - requested > 0.2
                                or (self.last_played is not None and now < self.last_played + INTERVAL_S)):
                            continue
                        self.last_played = now
                        self.backend.play()
                        self.played.put(context)
                    finally:
                        self.busy.clear()
            except Exception:
                if not self.stopped.is_set():
                    self.errors.put("Aviso sonoro indisponível. Confira a saída de áudio; a captura continua funcionando.")
            finally:
                self.ready.clear()
                self.busy.clear()
                if self.backend is not None:
                    self.backend.close()

        self.thread = threading.Thread(target=run, name="waiting-chime", daemon=True)
        self.thread.start()

    def play(self, context=None):
        if not self.ready.is_set() or self.stopped.is_set() or self.busy.is_set():
            return False
        self.busy.set()
        try:
            self.requests.put_nowait((self.clock(), context))
        except queue.Full:
            self.busy.clear()
            return False
        return True

    def poll_error(self):
        try:
            return self.errors.get_nowait()
        except queue.Empty:
            return None

    def poll_played(self):
        try:
            return self.played.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        self.stopped.set()
        if self.backend is not None and hasattr(self.backend, "cancel"):
            self.backend.cancel()
        self.thread.join(timeout=4)
