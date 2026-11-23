"""Captura independente da saída, com PulseAudio direto no WSLg e reconexão."""

import os
from pathlib import Path
import queue
import selectors
import shutil
import subprocess
import sys
import threading
import time


class InputError(RuntimeError):
    pass


class PulseInput:
    sample_rate = 44100
    name = "Microfone padrão · WSLg / PulseAudio"

    def __init__(self):
        local = Path(".runtime/audio/root/usr/bin/pacat").resolve()
        executable = str(local) if local.is_file() else shutil.which("pacat")
        if not executable:
            raise InputError("Falta pacat. Execute bash scripts/setup-audio-wsl.sh.")
        self.pending = b""
        self.selector = selectors.DefaultSelector()
        self.process = None
        try:
            self.process = subprocess.Popen([
                executable, "--record", "--raw", "--format=float32le",
                f"--rate={self.sample_rate}", "--channels=1",
                "--device=@DEFAULT_SOURCE@", "--latency-msec=100", "--process-time-msec=20",
                "--client-name=Xupon", "--stream-name=Microfone Xupon",
                "--server=" + os.environ.get("PULSE_SERVER", "unix:/mnt/wslg/PulseServer"),
            ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=sys.stderr, bufsize=0)
            self.selector.register(self.process.stdout, selectors.EVENT_READ)
        except Exception:
            self.close()
            raise

    def read(self, timeout):
        import numpy as np

        if not self.selector.select(timeout):
            return None
        chunk = os.read(self.process.stdout.fileno(), 3528)  # até 20 ms de float32 mono
        if not chunk:
            raise InputError("A conexão de entrada do PulseAudio foi encerrada.")
        self.pending += chunk
        complete = len(self.pending) // 4 * 4
        if not complete:
            return None
        samples = np.frombuffer(self.pending[:complete], dtype="<f4").copy()
        self.pending = self.pending[complete:]
        return samples

    def close(self):
        self.selector.close()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=1)
            self.process.stdout.close()


class SoundDeviceInput:
    def __init__(self, device):
        import sounddevice as sd

        info = sd.query_devices(device, "input")
        self.name = str(info["name"])
        self.sample_rate = int(info["default_samplerate"])
        self.queue = queue.Queue(maxsize=128)
        self.overflow = threading.Event()
        channels = 1
        try:
            sd.check_input_settings(device=device, channels=channels, samplerate=self.sample_rate, dtype="float32")
        except sd.PortAudioError:
            channels = min(2, int(info["max_input_channels"]))
            sd.check_input_settings(device=device, channels=channels, samplerate=self.sample_rate, dtype="float32")
        self.stream = sd.InputStream(
            device=device, channels=channels, samplerate=self.sample_rate,
            dtype="float32", blocksize=max(1, round(self.sample_rate * 0.02)), latency=0.2,
            callback=self._callback,
        )
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            raise

    def _callback(self, data, _count, _time, status):
        if status:
            self.overflow.set()
        try:
            self.queue.put_nowait(data.copy())
        except queue.Full:
            self.overflow.set()

    def read(self, timeout):
        if self.overflow.is_set():
            raise InputError("Houve perda de áudio na entrada.")
        if not self.stream.active:
            raise InputError("O dispositivo de entrada parou.")
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        try:
            self.stream.abort()
        finally:
            self.stream.close()


def open_input(device):
    if device is None and Path("/mnt/wslg/PulseServer").is_socket():
        return PulseInput()
    return SoundDeviceInput(device)


class Microphone:
    """Não fabrica silêncio: só informa reconexão ou devolve áudio recebido."""

    STALL_S = 1.5
    RETRY_S = 0.5
    MAX_FAILURES = 3
    HEALTHY_S = 10

    def __init__(self, device, status, factory=open_input, clock=time.monotonic):
        self.device, self.status, self.factory, self.clock = device, status, factory, clock
        self.source = None
        self.sample_rate = 16000
        self.name = "Conectando ao microfone…"
        self.generation = 0
        self.failures = 0
        self.retry_at = 0.0
        self.last_audio = self.clock()
        self.healthy_since = None
        self.waiting = True

    def _recover(self, reason):
        self.failures += 1
        self.waiting = True
        self.healthy_since = None
        self.status(True, f"{reason} Reconectando microfone ({self.failures}/{self.MAX_FAILURES})…", self.name)
        self.close()
        if self.failures >= self.MAX_FAILURES:
            raise InputError("Não foi possível recuperar o microfone após 3 tentativas. Verifique a entrada de áudio.")
        self.retry_at = self.clock() + self.RETRY_S

    def read(self, timeout=0.02):
        if self.source is None:
            if self.clock() < self.retry_at:
                time.sleep(timeout)
                return None
            try:
                self.source = self.factory(self.device)
            except Exception:
                self._recover("Não foi possível abrir a entrada.")
                return None
            self.name, self.sample_rate = self.source.name, self.source.sample_rate
            self.generation += 1
            self.last_audio = self.clock()
        try:
            samples = self.source.read(timeout)
        except (InputError, OSError):
            self._recover("A conexão de áudio caiu.")
            return None
        now = self.clock()
        if samples is None:
            if now - self.last_audio >= self.STALL_S:
                self._recover("O microfone deixou de enviar áudio.")
            return None
        self.last_audio = now
        if self.waiting:
            self.waiting = False
            self.healthy_since = now
            self.status(False, "", self.name)
        if self.healthy_since is not None and now - self.healthy_since >= self.HEALTHY_S:
            self.failures = 0
        return samples

    def close(self):
        source, self.source = self.source, None
        if source is not None:
            source.close()
