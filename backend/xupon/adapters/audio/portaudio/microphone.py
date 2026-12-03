"""Open the selected input device and recover from disconnects."""

from __future__ import annotations

import os
import queue
import selectors
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from xupon.adapters.audio.portaudio.devices import default_device
from xupon.bootstrap.regional import message as localized
from xupon.storage.provider_details import error_message
from xupon.voice_interaction.devices.ports import (
    DeviceStatus,
    FloatSamples,
    InputSource,
)


class InputError(RuntimeError):
    """A capture fault that requires reopening the input device."""

    pass


class PulseInput:
    """Capture the WSLg default source as little-endian mono float32."""

    sample_rate = 44100
    name = localized("microphone.default_microphone_wslg_pulseaudio")

    def __init__(self) -> None:
        """Start pacat at 44.1 kHz and register its stdout for timed reads."""
        local = Path(".runtime/audio/root/usr/bin/pacat").resolve()
        executable = str(local) if local.is_file() else shutil.which("pacat")
        if not executable:
            raise InputError(localized("microphone.pacat_is_missing_run_bash_scripts"))
        self.pending = b""
        self.selector = selectors.DefaultSelector()
        self.process = None
        try:
            self.process = subprocess.Popen(
                [
                    executable,
                    "--record",
                    "--raw",
                    "--format=float32le",
                    f"--rate={self.sample_rate}",
                    "--channels=1",
                    "--device=@DEFAULT_SOURCE@",
                    "--latency-msec=100",
                    "--process-time-msec=20",
                    "--client-name=Xupon",
                    "--stream-name=Xupon Microphone",
                    "--server="
                    + os.environ.get("PULSE_SERVER", "unix:/mnt/wslg/PulseServer"),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=sys.stderr,
                bufsize=0,
            )
            assert self.process.stdout is not None
            self.selector.register(self.process.stdout, selectors.EVENT_READ)
        except Exception:
            self.close()
            raise

    def read(self, timeout: float) -> FloatSamples | None:
        """Wait up to timeout seconds. Carry partial four-byte samples into the next read and raise InputError on EOF."""
        import numpy as np

        if not self.selector.select(timeout):
            return None
        assert self.process is not None and self.process.stdout is not None
        chunk = os.read(
            self.process.stdout.fileno(), 3528
        )  # At most 20 ms of mono float32.
        if not chunk:
            raise InputError(
                localized("microphone.the_pulseaudio_input_connection_closed")
            )
        self.pending += chunk
        complete = len(self.pending) // 4 * 4
        if not complete:
            return None
        samples = np.frombuffer(self.pending[:complete], dtype="<f4").copy()
        self.pending = self.pending[complete:]
        return samples

    def close(self) -> None:
        """Close the selector and reap pacat, killing it if graceful termination stalls."""
        self.selector.close()
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=1)
            if self.process.stdout is not None:
                self.process.stdout.close()


class SoundDeviceInput:
    """Copy PortAudio callback buffers into a bounded queue for the capture loop."""

    def __init__(self, device: int | None) -> None:
        """Open the selected device at its native rate. Retry with up to two channels when mono is unsupported."""
        import sounddevice as sd

        if device is None:
            device = default_device("input")
        if device is None:
            raise InputError(localized("microphone.no_default_input"))
        info = sd.query_devices(device, "input")
        self.name = str(info["name"])
        self.sample_rate = int(info["default_samplerate"])
        self.queue: queue.Queue[FloatSamples] = queue.Queue(maxsize=128)
        self.overflow = threading.Event()
        channels = 1
        try:
            sd.check_input_settings(
                device=device,
                channels=channels,
                samplerate=self.sample_rate,
                dtype="float32",
            )
        except sd.PortAudioError:
            channels = min(2, int(info["max_input_channels"]))
            sd.check_input_settings(
                device=device,
                channels=channels,
                samplerate=self.sample_rate,
                dtype="float32",
            )
        self.stream = sd.InputStream(
            device=device,
            channels=channels,
            samplerate=self.sample_rate,
            dtype="float32",
            blocksize=max(1, round(self.sample_rate * 0.02)),
            latency=0.2,
            callback=self._callback,
        )
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            raise

    def _callback(
        self, data: FloatSamples, _count: int, _time: object, status: object
    ) -> None:
        """Copy samples before PortAudio reuses its buffer. Flag dropped frames for the consumer."""
        if status:
            self.overflow.set()
        try:
            self.queue.put_nowait(data.copy())
        except queue.Full:
            self.overflow.set()

    def read(self, timeout: float) -> FloatSamples | None:
        """Return a queued block within timeout seconds. Raise InputError after overflow or device loss."""
        if self.overflow.is_set():
            raise InputError(localized("microphone.input_audio_was_lost"))
        if not self.stream.active:
            raise InputError(localized("microphone.the_input_device_stopped"))
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        """Abort pending capture and release the PortAudio stream."""
        try:
            self.stream.abort()
        finally:
            self.stream.close()


def open_input(device: int | None) -> InputSource:
    """Open WSLg PulseAudio for the default device when available, otherwise open PortAudio."""
    if device is None and Path("/mnt/wslg/PulseServer").is_socket():
        try:
            return PulseInput()
        except (InputError, OSError):
            return SoundDeviceInput(None)
    return SoundDeviceInput(device)


class Microphone:
    """Reconnect a stalled input and advance its generation so callers can discard stale frames."""

    STALL_S = 1.5
    RETRY_S = 0.5
    MAX_FAILURES = 3
    HEALTHY_S = 10

    def __init__(
        self,
        device: int | None,
        status: DeviceStatus,
        factory: Callable[[int | None], InputSource] = open_input,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start disconnected. The first read opens the device and reports its name via status."""
        self.device, self.status, self.factory, self.clock = (
            device,
            status,
            factory,
            clock,
        )
        self.source: InputSource | None = None
        self.sample_rate = 16000
        self.name = localized("microphone.connecting_to_the_microphone")
        self.generation = 0
        self.failures = 0
        self.retry_at = 0.0
        self.last_audio = self.clock()
        self.healthy_since: float | None = None
        self.waiting = True

    def _recover(self, reason: str) -> None:
        """Close the failed source and delay the next attempt. Raise InputError when the retry budget is exhausted."""
        self.failures += 1
        self.waiting = True
        self.healthy_since = None
        self.status(
            True,
            localized(
                "microphone.reconnecting_to_the_microphone",
                reason=reason,
                failures=self.failures,
                MAX_FAILURES=self.MAX_FAILURES,
            ),
            self.name,
        )
        self.close()
        if self.failures >= self.MAX_FAILURES:
            raise InputError(
                localized("microphone.the_microphone_could_not_reconnect_after")
                + " "
                + reason
            )
        self.retry_at = self.clock() + self.RETRY_S

    def read(self, timeout: float = 0.02) -> FloatSamples | None:
        """Poll the current input and reopen it after a stall or disconnect.

        Args:
            timeout: Seconds to wait for a block or during reconnect backoff.

        Returns:
            Mono float32 samples at sample_rate, or None while waiting.
            A successful reopen advances generation so callers can discard old PCM.

        Raises:
            InputError: Consecutive failures exhausted the retry budget. A short
                burst of healthy audio does not reset the budget on a flapping device.
        """
        if self.source is None:
            if self.clock() < self.retry_at:
                time.sleep(timeout)
                return None
            try:
                self.source = self.factory(self.device)
            except Exception as error:
                self._recover(
                    error_message(str(error))
                    or localized("microphone.unable_to_open_the_input")
                )
                return None
            self.name, self.sample_rate = self.source.name, self.source.sample_rate
            self.generation += 1
            self.last_audio = self.clock()
        try:
            samples = self.source.read(timeout)
        except (InputError, OSError):
            self._recover(localized("microphone.audio_disconnected"))
            return None
        now = self.clock()
        if samples is None:
            if now - self.last_audio >= self.STALL_S:
                self._recover(
                    localized("microphone.the_microphone_stopped_sending_audio")
                )
            return None
        self.last_audio = now
        if self.waiting:
            self.waiting = False
            self.healthy_since = now
            self.status(False, "", self.name)
        if (
            self.healthy_since is not None
            and now - self.healthy_since >= self.HEALTHY_S
        ):
            self.failures = 0
        return samples

    def close(self) -> None:
        """Detach and close the active source. A later read can open a new generation."""
        source, self.source = self.source, None
        if source is not None:
            source.close()
