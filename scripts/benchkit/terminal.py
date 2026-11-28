"""Drive a real terminal from a PTY, outside the measured application cgroup."""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from collections import defaultdict
from pathlib import Path
from typing import TextIO

from benchkit.catalog import ROOT
from benchkit.resources import Groups, Sample, throttled


class Session:
    """Observe worker events beside the normal frontend protocol and drain terminal output."""

    def __init__(
        self,
        binary: Path,
        root: Path,
        control: Path,
        env: dict[str, str],
        groups: Groups,
    ) -> None:
        """Start only the release application and its descendants in the app cgroup."""
        self.root, self.control, self.groups, self.env = root, control, groups, env
        self.trace = (control / "events").open(encoding="ascii")
        self.samples: list[Sample] = []
        self.firmware: list[tuple[float, int | None]] = []
        self.gaps: list[float] = []
        self.events: dict[str, list[tuple[float, int]]] = defaultdict(list)
        self.sequence = 0
        self.lost = 0
        self.peak_window: TextIO | None = None
        self.phase_memory: dict[str, int | str] = {}
        self.last_frame = 0.0
        self.status: int | None = None
        self.feeder: subprocess.Popen[bytes] | None = None
        self.on_pi = Path("/proc/device-tree/model").exists()
        args = [
            str(binary),
            "--pipeline",
            "legacy",
            "--python",
            str(root / "bench-python"),
            "--model",
            str(root / "models/hey_jarvis_v0.1.onnx"),
            "--word",
            "hey jarvis",
            "--threshold",
            "0.5",
            "--confirm-frames",
            "2",
        ]
        self.started = time.monotonic()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                groups.enroll_child()
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
                os.chdir(root)
                os.execve(binary, args, env)
            finally:
                os._exit(127)

    def tick(self) -> None:
        """Consume fresh evidence and sample RSS-independent kernel counters outside the app."""
        if select.select([self.fd], [], [], 0.025)[0]:
            try:
                os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
        for line in self.trace:
            stamp, kind, num = line.split()
            when, value = int(stamp) / 1e9, int(num)
            if kind == "frame":
                if self.sequence:
                    self.gaps.append(round((when - self.last_frame) * 1000, 3))
                    self.lost += abs(value - self.sequence - 1)
                else:
                    self.lost += abs(value - 1)
                    self.events["first_frame"].append((when, value))
                self.last_frame, self.sequence = when, value
            else:
                self.events[kind].append((when, value))
                if kind == "input_lost":
                    self.lost += (value + 1279) // 1280
                if kind in {
                    "worker_error",
                    "model_failed",
                    "services_failed",
                    "disconnected",
                    "network_attempt",
                }:
                    raise RuntimeError(f"Worker reported {kind}")
        elapsed = time.monotonic() - self.started
        if (
            not self.samples
            or elapsed >= float(self.samples[-1]["elapsed_s"] or 0) + 0.25
        ):
            self.samples.append(self.groups.sample(self.started))
        if self.on_pi and (not self.firmware or elapsed - self.firmware[-1][0] >= 5):
            self.firmware.append((round(elapsed, 3), throttled()))
        if self.status is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)
        if self.feeder is not None and self.feeder.poll() not in (None, 0):
            raise RuntimeError("Physical reference playback failed")

    def wait(self, kind: str, index: int = 0, timeout: float = 30) -> tuple[float, int]:
        """Wait for an exact event occurrence and detect early product exit."""
        deadline = time.monotonic() + timeout
        while len(self.events[kind]) <= index:
            if self.status is not None or time.monotonic() > deadline:
                recent = [k for k, v in self.events.items() if v]
                raise RuntimeError(
                    f"Missing {kind}[{index}], exit={self.status}, observed={recent}"
                )
            self.tick()
        return self.events[kind][index]

    def listen(self, seconds: float) -> None:
        """Keep the PTY and sampler live for the entire workload interval."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self.tick()
            if self.status is not None:
                raise RuntimeError(f"Terminal exited during listening: {self.status}")

    def stimulate(self) -> None:
        """Supply the same reference through a replay source or the actual output and microphone."""
        if self.env["XUPON_BENCH_AUDIO"] == "physical":
            if self.feeder and self.feeder.poll() is None:
                raise RuntimeError("Previous acoustic stimulus has not drained")
            self.feeder = subprocess.Popen(
                [sys.executable, str(ROOT / "scripts/bench-stimulus.py")], env=self.env
            )
        else:
            (self.control / "stimulate").touch()

    def phase_peak(self, beginning: int) -> int | None:
        """Read the phase-local high water mark or bracket it on kernels without reset support."""
        end = self.groups.sample(self.started)
        readings = [
            value
            for row in [*self.samples[beginning:], end]
            if (value := row["app_bytes"]) is not None
        ]
        if not readings or end["peak_bytes"] is None:
            return None
        lower, upper = int(max(readings)), int(end["peak_bytes"])
        if self.peak_window:
            self.peak_window.seek(0)
            lower = upper = int(self.peak_window.read().strip())
        self.phase_memory = {
            "method": "kernel-window"
            if self.peak_window
            else "sampled-with-lifetime-bound",
            "lower_bytes": lower,
            "upper_bytes": upper,
        }
        return lower

    def key(self, value: bytes) -> float:
        """Timestamp actual keyboard input on the same monotonic clock used by the worker."""
        before = time.monotonic()
        os.write(self.fd, value)
        return before

    def quit(self) -> None:
        """Require normal frontend exit and the removal of its embedded worker snapshot."""
        self.key(b"q")
        deadline = time.monotonic() + 15
        while self.status is None and time.monotonic() < deadline:
            self.tick()
        if self.status != 0 or any((self.root / ".runtime/worker").iterdir()):
            raise RuntimeError(f"Unclean packaged shutdown, exit={self.status}")
        if self.groups.remaining():
            raise RuntimeError("Product descendants survived frontend exit")

    def close(self) -> None:
        """Reap the terminal and optional stimulus on every exit path."""
        if self.feeder:
            if self.feeder.poll() is None:
                self.feeder.kill()
            self.feeder.wait()
        if self.peak_window:
            self.peak_window.close()
        if self.status is None or self.groups.app is None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if self.status is None:
                os.waitpid(self.pid, 0)
        self.groups.cleanup()
        os.close(self.fd)
        self.trace.close()
