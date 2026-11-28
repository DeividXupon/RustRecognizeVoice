"""Play preloaded listening cues without delaying microphone capture."""

from __future__ import annotations

import base64
import io
import math
import os
import queue
import shutil
import struct
import subprocess
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path

from xupon.bootstrap.regional import message as localized

INTERVAL_S = 3.5


def chime_pcm(rate: int = 44_100) -> bytes:
    """Generate the notification tone as little-endian mono PCM16 at the requested rate in Hz."""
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


def chime_wav() -> bytes:
    """Wrap the default chime in a mono WAV for the Windows helper."""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 44_100, 0, "NONE", "not compressed"))
        wav.writeframes(chime_pcm())
    return output.getvalue()


WINDOWS_CHIME = r"""
$ErrorActionPreference = 'Stop'
$player = $null
$stream = $null
# The Python side waits for each line before reporting the cue as ready or played.
function Reply([string]$message) { [Console]::Out.WriteLine($message); [Console]::Out.Flush() }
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
    """Control a persistent Windows sound player over acknowledged text commands."""
    def __init__(self) -> None:
        """Launch the helper with separate pipes for commands and playback acknowledgements."""
        executable = shutil.which("powershell.exe")
        if not executable:
            raise RuntimeError(localized("chime.windows_powershell_is_unavailable_for_the"))
        encoded = base64.b64encode(WINDOWS_CHIME.encode("utf-16le")).decode("ascii")
        self.messages: queue.Queue[str] = queue.Queue()
        self.process = subprocess.Popen(
            [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1,
        )

        assert self.process.stdin is not None and self.process.stdout is not None
        self.commands, self.replies = self.process.stdin, self.process.stdout

        def read() -> None:
            """Queue each response and wake waiters when the pipe closes."""
            try:
                for line in self.replies:
                    self.messages.put(line.strip())
            finally:
                self.messages.put("closed")

        self.reader = threading.Thread(target=read, name="chime-replies", daemon=True)
        self.reader.start()

    def receive(self, expected: str, timeout: float) -> None:
        """Wait up to timeout seconds for an expected acknowledgement, surfacing a helper failure."""
        try:
            message = self.messages.get(timeout=timeout)
        except queue.Empty as error:
            raise RuntimeError(localized("chime.chime_output_failed_to_respond")) from error
        if message != expected:
            raise RuntimeError(localized("chime.could_not_play_the_chime_through"))

    def prepare(self) -> None:
        """Send the encoded WAV and wait for the helper to confirm it is ready."""
        self.commands.write(base64.b64encode(chime_wav()).decode("ascii") + "\n")
        self.commands.flush()
        self.receive("ready", 10)

    def play(self) -> None:
        """Request one playback and wait for the played acknowledgement."""
        self.commands.write("play\n")
        self.commands.flush()
        self.receive("played", 3)

    def close(self) -> None:
        """Terminate the helper and release the reply thread and both pipes."""
        self.cancel()
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.reader.join(timeout=1)
        self.commands.close()
        self.replies.close()

    def cancel(self) -> None:
        """Interrupt an active helper process so shutdown does not wait for sound to finish."""
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                pass


class LocalChime:
    """Play the notification tone through the default PortAudio output."""
    def __init__(self) -> None:
        """Prepare a mono stream at the device's native sample rate."""
        import sounddevice as sd

        rate = int(sd.query_devices(kind="output")["default_samplerate"])
        self.pcm = chime_pcm(rate)
        self.output = sd.RawOutputStream(samplerate=rate, channels=1, dtype="int16", latency=0.1)

    def prepare(self) -> None:
        """The local stream is allocated during construction, so this backend is ready immediately."""
        pass

    def play(self) -> None:
        """Start the output, write one cue and stop the stream."""
        self.output.start()
        try:
            self.output.write(self.pcm)
        finally:
            self.output.stop()

    def close(self) -> None:
        """Release the PortAudio output."""
        self.output.close()


def default_backend() -> WindowsChime | LocalChime:
    """Select the host player on WSL or the local device on native systems."""
    release = Path("/proc/sys/kernel/osrelease")
    windows = os.name == "nt" or (release.is_file() and "microsoft" in release.read_text().lower())
    return WindowsChime() if windows else LocalChime()


class NotificationSound:
    """Run rate-limited chimes in the background and report completions to the capture loop."""
    def __init__(
        self, backend_factory: Callable[[], WindowsChime | LocalChime] = default_backend,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start an owned player and drop requests that have gone stale while queued."""
        self.clock = clock
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.busy = threading.Event()
        self.requests: queue.Queue[tuple[float, dict[str, object] | None]] = queue.Queue(maxsize=1)
        self.errors: queue.Queue[str] = queue.Queue()
        self.played: queue.Queue[dict[str, object] | None] = queue.Queue()
        self.backend: WindowsChime | LocalChime | None = None
        self.last_played: float | None = None

        def run() -> None:
            """Prepare the backend and report only chimes actually played."""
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
                    self.errors.put(localized("chime.chime_unavailable_check_audio_output_capture"))
            finally:
                self.ready.clear()
                self.busy.clear()
                if self.backend is not None:
                    self.backend.close()

        self.thread = threading.Thread(target=run, name="waiting-chime", daemon=True)
        self.thread.start()

    def play(self, context: dict[str, object] | None = None) -> bool:
        """Enqueue the cue with its request context if the player is ready and idle."""
        if not self.ready.is_set() or self.stopped.is_set() or self.busy.is_set():
            return False
        self.busy.set()
        try:
            self.requests.put_nowait((self.clock(), context))
        except queue.Full:
            self.busy.clear()
            return False
        return True

    def poll_error(self) -> str | None:
        """Consume a display-safe backend failure without blocking."""
        try:
            return self.errors.get_nowait()
        except queue.Empty:
            return None

    def poll_played(self) -> dict[str, object] | None:
        """Return context for the next acknowledged playback."""
        try:
            return self.played.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        """Stop the player, interrupt cancellable output and join its worker."""
        self.stopped.set()
        if self.backend is not None and hasattr(self.backend, "cancel"):
            self.backend.cancel()
        self.thread.join(timeout=4)
