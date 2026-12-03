"""Exchange timestamped capture frames and acknowledged playback with the WASAPI host."""

from __future__ import annotations

import json
import queue
import struct
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO, BinaryIO, Protocol, Self

import numpy as np

from xupon.adapters.audio.windows_host.paths import HOST_PATH
from xupon.bootstrap.regional import message as localized
from xupon.storage.activity import device
from xupon.storage.telemetry import log
from xupon.voice_interaction.devices.errors import AudioHostError
from xupon.voice_interaction.devices.events import HostEvent, parse_host_event
from xupon.voice_interaction.devices.ports import DeviceStatus, FloatSamples

MAX_PACKET = 65536
COMMAND, OUTPUT_PCM, CAPTURE_PCM, EVENT = 1, 2, 3, 4
MAX_BUFFER_FRAMES = 48000  # Two seconds at the 24 kHz output rate.


def _packet(kind: int, payload: bytes) -> bytes:
    """Prefix a nonempty payload with its bounded little-endian length and packet kind."""
    if not payload or len(payload) + 1 > MAX_PACKET:
        raise AudioHostError(localized("client.invalid_audio_packet"))
    return struct.pack("<IB", len(payload) + 1, kind) + payload


def _read_exact(source: IO[bytes], length: int) -> bytes:
    """Accumulate exactly length bytes across short reads. Raise EOFError on a closed pipe."""
    result = bytearray()
    while len(result) < length:
        data = source.read(length - len(result))
        if not data:
            raise EOFError()
        result.extend(data)
    return bytes(result)


class HostProcessFactory(Protocol):
    """Open a native child with separate audio, control and diagnostic pipes."""

    def __call__(
        self,
        argv: Sequence[str],
        /,
        *,
        stdin: int,
        stdout: int,
        stderr: int,
        bufsize: int,
    ) -> subprocess.Popen[bytes]:
        """Start the host and return the process that owns the packet streams."""
        ...


class AudioHost:
    """Own the native subprocess, its device generation, and the output acknowledgement queue."""

    sample_rate = 16000

    def __init__(
        self,
        executable: str | Path | None = None,
        status: DeviceStatus | None = None,
        process_factory: HostProcessFactory = subprocess.Popen,
        diagnostic_silence: bool = False,
    ) -> None:
        """Start the host and wait for its first device event. Close all resources if startup fails."""
        self.name = localized("client.default_windows_microphone")
        self.output_name = localized("windows_output")
        self.waiting = True
        self.generation = 0
        self.supports_barge_in = False
        self._wire_generation = 0
        self._status = status
        self._capture: queue.Queue[FloatSamples] = queue.Queue(maxsize=100)
        self._events: queue.Queue[HostEvent] = queue.Queue(maxsize=512)
        self._capture_sequence = 0
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._write_lock = threading.Lock()
        self._condition = threading.Condition()
        self._error: str | None = None
        self._output_turn: int | None = None
        self._sent = self._played = 0
        self._process = None
        self._stderr_thread: threading.Thread | None = None
        path = Path(executable or HOST_PATH).resolve()
        if not path.is_file():
            raise AudioHostError(localized("client.set_up_windows_audio_with_bash"))
        try:
            argv = [str(path)] + (
                ["--diagnostic-silence"] if diagnostic_silence else []
            )
            self._process = process_factory(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            if self._process.stderr is not None:
                self._stderr_thread = threading.Thread(
                    target=self._drain_stderr,
                    args=(self._process.stderr,),
                    name="xupon-audio-diagnostics",
                    daemon=True,
                )
                self._stderr_thread.start()
            self._thread = threading.Thread(
                target=self._read, name="xupon-audio-host", daemon=True
            )
            self._thread.start()
            if not self._ready.wait(15):
                raise AudioHostError(localized("client.the_windows_audio_host_did_not"))
            if self._error:
                raise AudioHostError(self._error)
        except Exception:
            self.close()
            raise

    def _drain_stderr(self, source: BinaryIO) -> None:
        """Keep the native pipe flowing and log only the occurrence of diagnostic output."""
        reported = False
        try:
            while source.read(4096):
                if not reported:
                    log(
                        "audio-host",
                        "warning",
                        "audio_host_stderr",
                        "Native audio host reported diagnostic output.",
                    )
                    reported = True
        except (OSError, ValueError):
            pass

    def __enter__(self) -> Self:
        """Return the connected host for the lifetime of the context."""
        return self

    def __exit__(self, *_args: object) -> None:
        """Shut down the host even if the caller exits with an exception."""
        self.close()

    def _send(self, kind: int, payload: bytes) -> None:
        """Serialize a complete frame under the write lock. Translate closed pipes into AudioHostError."""
        if self._closed.is_set() or self._error:
            raise AudioHostError(self._error or localized("client.audio_host_closed"))
        try:
            with self._write_lock:
                if self._process is None or self._process.stdin is None:
                    raise OSError("audio host pipe closed")
                packet = memoryview(_packet(kind, payload))
                while packet:
                    count = self._process.stdin.write(packet)
                    if not count:
                        raise OSError("audio host pipe closed")
                    packet = packet[count:]
                self._process.stdin.flush()
        except (OSError, ValueError) as error:
            raise AudioHostError(
                localized("client.the_windows_audio_connection_closed")
            ) from error

    def _command(self, command: str, **fields: object) -> None:
        """Send a UTF-8 JSON control message through the framed host channel."""
        self._send(COMMAND, json.dumps(dict(command=command, **fields)).encode())

    def _clear_capture(self) -> None:
        """Discard queued samples after a discontinuity so two generations cannot be joined."""
        while True:
            try:
                self._capture.get_nowait()
            except queue.Empty:
                break

    def _event(self, event: HostEvent) -> None:
        """Apply device and playback acknowledgements before publishing the event to consumers."""
        kind = event.get("event")
        message_code = event.get("message_code")
        if message_code in (
            "output_muted",
            "output_overflow",
            "capture_gap",
            "capture_backlog",
            "devices_reconnecting",
            "devices_waiting",
            "output_failed",
            "output_unavailable",
            "device_lost",
            "audio_reconnecting",
        ):
            event["message"] = localized(
                f"host.{message_code}", device=event.get("device", self.output_name)
            )
        if kind in ("ready", "device_changed"):
            self._wire_generation = event["generation"]
            self._capture_sequence = 0
            self.generation += 1
            self.name = event.get("input_name", self.name)
            self.output_name = event.get("output_name", self.output_name)
            self.waiting = bool(event.get("waiting", False))
            self.supports_barge_in = bool(event.get("aec_ready", False))
            self._clear_capture()
            device("output", "lost" if self.waiting else "ready", self.output_name)
            if self._status:
                self._status(self.waiting, event.get("message", ""), self.name)
            self._ready.set()
        elif kind == "aec":
            self.supports_barge_in = bool(event.get("ready", False))
        elif kind == "capture_gap":
            self.generation += 1
            self._capture_sequence = max(
                self._capture_sequence, int(event.get("discard_through_sequence", 0))
            )
            self._clear_capture()
        elif kind == "fatal":
            device("output", "lost", self.output_name)
            log("audio-host", "error", "audio_host_fatal", "Native audio host stopped.")
            self._error = event.get(
                "message", localized("client.windows_audio_stopped")
            )
            self.waiting = True
            self.supports_barge_in = False
            self._ready.set()
        with self._condition:
            if event.get("turn_id") == self._output_turn:
                self._played = max(
                    self._played, int(event.get("played_frames", self._played))
                )
                if kind in ("drained", "cancelled", "error"):
                    self._output_turn = None
                self._condition.notify_all()
        self._queue_event(event)

    def _queue_event(self, event: HostEvent) -> None:
        """Enqueue a host notification. Treat a full queue as fatal to avoid losing playback acknowledgements."""
        try:
            self._events.put_nowait(event)
        except queue.Full:
            self._error = localized("client.audio_events_are_no_longer_being")
            raise ValueError("audio event consumer stalled")

    def _read(self) -> None:
        """Demultiplex event and PCM packets, dropping capture from obsolete device generations."""
        try:
            if self._process is None or self._process.stdout is None:
                raise EOFError()
            while not self._closed.is_set():
                length = struct.unpack("<I", _read_exact(self._process.stdout, 4))[0]
                if not 1 < length <= MAX_PACKET:
                    raise ValueError("invalid packet size")
                data = _read_exact(self._process.stdout, length)
                if data[0] == EVENT:
                    self._event(parse_host_event(json.loads(data[1:].decode("utf-8"))))
                elif data[0] == CAPTURE_PCM:
                    if len(data) < 27 or (len(data) - 25) % 2:
                        raise ValueError("invalid capture frame")
                    generation, sequence, qpc_100ns = struct.unpack("<QQQ", data[1:25])
                    if (
                        generation != self._wire_generation
                        or sequence <= self._capture_sequence
                    ):
                        continue
                    self._capture_sequence = sequence
                    pcm = (
                        np.frombuffer(data[25:], dtype="<i2").astype(np.float32)
                        / 32768.0
                    )
                    try:
                        self._capture.put_nowait(pcm)
                    except queue.Full:
                        self.generation += 1
                        self._clear_capture()
                        self._capture.put_nowait(pcm)
                        self._queue_event(
                            dict(
                                event="capture_gap",
                                message=localized("client.capture_queue_overflow"),
                            )
                        )
                else:
                    raise ValueError("unknown audio host packet")
        except (EOFError, OSError, ValueError, TypeError, KeyError):
            if not self._closed.is_set():
                self._error = self._error or localized(
                    "client.the_windows_audio_host_disconnected_check"
                )
                self.waiting = True
                self.supports_barge_in = False
                try:
                    self._events.put_nowait(dict(event="fatal", message=self._error))
                except queue.Full:
                    pass  # read()/write_output() surface the fatal consumer error.
                with self._condition:
                    self._condition.notify_all()
        finally:
            self._ready.set()

    def read(self, timeout: float = 0.02) -> FloatSamples | None:
        """Return mono 16 kHz samples within timeout seconds. Surface a host disconnect as AudioHostError."""
        if self._error:
            raise AudioHostError(self._error)
        try:
            return self._capture.get(timeout=timeout)
        except queue.Empty:
            return None

    def begin_output(self, turn_id: int) -> None:
        """Start an unsigned 64-bit turn and reset its sent and played frame counters."""
        if type(turn_id) is not int or not 0 <= turn_id < 2**64:
            raise ValueError(localized("client.turn_id_must_be_a_u64"))
        with self._condition:
            self._output_turn = turn_id
            self._sent = self._played = 0
            self._condition.notify_all()
        self._command("begin", turn_id=turn_id)

    def write_output(self, turn_id: int, pcm: bytes | bytearray | memoryview) -> bool:
        """Send aligned mono PCM16 with a two-second backlog limit. Return False if the turn is replaced."""
        if not isinstance(pcm, (bytes, bytearray, memoryview)) or len(pcm) % 2:
            raise ValueError(localized("client.output_must_be_mono_int16_pcm"))
        for offset in range(0, len(pcm), 4800):
            chunk = bytes(pcm[offset : offset + 4800])
            with self._condition:
                deadline = time.monotonic() + 10
                while self._sent - self._played + len(chunk) // 2 > MAX_BUFFER_FRAMES:
                    if self._closed.is_set() or self._error:
                        raise AudioHostError(
                            self._error or localized("client.host_closed")
                        )
                    if self._output_turn != turn_id:
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AudioHostError(
                            localized(
                                "client.windows_audio_output_stopped_consuming_audio"
                            )
                        )
                    self._condition.wait(min(0.1, remaining))
                if self._output_turn != turn_id:
                    return False
                self._sent += len(chunk) // 2
            self._send(OUTPUT_PCM, struct.pack("<Q", turn_id) + chunk)
        return True

    def finish_output(self, turn_id: int) -> None:
        """Mark the last sample of a turn so the host can acknowledge physical drain."""
        self._command("finish", turn_id=turn_id)

    def cancel_output(self, turn_id: int) -> None:
        """Wake blocked writers and ask the host to discard buffered samples for the turn."""
        with self._condition:
            if self._output_turn == turn_id:
                self._output_turn = None
            self._condition.notify_all()
        self._command("cancel", turn_id=turn_id)

    def poll_output(self) -> HostEvent | None:
        """Consume one host notification without blocking the event loop."""
        try:
            return self._events.get_nowait()
        except queue.Empty:
            return None

    def close(self) -> None:
        """Wake pending writers, reap the subprocess and release its pipes and log. Safe to call twice."""
        if self._closed.is_set():
            return
        try:
            if self._process and self._process.poll() is None and not self._error:
                self._command("shutdown")
        except AudioHostError:
            pass
        self._closed.set()
        with self._condition:
            self._condition.notify_all()
        if self._process:
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=3)
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=1)
            for pipe in (
                self._process.stdin,
                self._process.stdout,
                self._process.stderr,
            ):
                if pipe:
                    pipe.close()
        if getattr(self, "_thread", None):
            self._thread.join(timeout=1)
