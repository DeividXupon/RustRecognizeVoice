"""Account for the whole application in a fresh delegated Linux cgroup v2 subtree."""

from __future__ import annotations

import os
import re
import resource
import subprocess
import time
from pathlib import Path
from typing import TextIO

from benchkit.catalog import MIB

Sample = dict[str, int | float | None]


def counter(path: Path) -> int | None:
    """Keep unavailable kernel counters distinct from measured zero."""
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def keyed(path: Path, key: str) -> int | None:
    """Read a named integer from a kernel key/value file."""
    try:
        for line in path.read_text().splitlines():
            parts = line.split()
            if parts[0].rstrip(":") == key:
                return int(parts[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def group_pss(group: Path) -> int | None:
    """Sum proportional resident KiB for this run's processes when kernel charging is unavailable."""
    total = 0
    for pid in (group / "cgroup.procs").read_text().split():
        amount = keyed(Path("/proc") / pid / "smaps_rollup", "Pss")
        if amount is None:
            return None
        total += amount
    return total


def board_model() -> str:
    """Read the device-tree board name without exposing a serial number."""
    try:
        return Path("/proc/device-tree/model").read_text().strip("\0\n")
    except OSError:
        return "unavailable"


def reference_board(model: str, arch: str) -> bool:
    """Recognize only the ARM64 B+ board used to set the release budgets."""
    return arch == "aarch64" and model.partition(" Rev ")[0] in (
        "Raspberry Pi 3 Model B Plus",
        "Raspberry Pi 3 Model B+",
    )


def firmware_issue(readings: object) -> str | None:
    """Require start/end firmware evidence and reject current or newly latched power limits."""
    if not isinstance(readings, list) or len(readings) < 2:
        return "Missing firmware throttle/undervoltage readings"
    flags = []
    for row in readings:
        if (
            not isinstance(row, (tuple, list))
            or len(row) != 2
            or type(row[1]) is not int
            or row[1] < 0
        ):
            return "Invalid firmware throttle/undervoltage reading"
        flags.append(row[1])
    if any(bits & 15 or bits & ~flags[0] for bits in flags):
        return "Pi firmware reported power or thermal limiting during measurement"
    return None


class Groups:
    """Move only the current scope's observer and the benchmark child into separate leaves."""

    def __init__(self, scope: str, limited: bool) -> None:
        """Use the scope minted by the launcher. Never modify the caller's original cgroup."""
        self.app: Path | None = None
        self.observer: Path | None = None
        self.issue = ""
        self.limits: dict[str, str] = {}
        if not scope:
            self.issue = "No delegated cgroup v2 scope"
            return
        relative = next(
            (
                s[3:]
                for s in Path("/proc/self/cgroup").read_text().splitlines()
                if s.startswith("0::")
            ),
            "",
        )
        parent = Path("/sys/fs/cgroup") / relative.lstrip("/")
        if (
            not re.fullmatch(r"xupon-bench-[a-f0-9-]{36}\.scope", scope)
            or parent.name != scope
        ):
            raise ValueError("Expected the collector's newly delegated benchmark scope")
        try:
            observer = parent / "collector"
            observer.mkdir()
            (observer / "cgroup.procs").write_text(str(os.getpid()))
            controllers = set((parent / "cgroup.controllers").read_text().split()) & {
                "cpu",
                "memory",
            }
            if controllers:
                (parent / "cgroup.subtree_control").write_text(
                    " ".join("+" + c for c in sorted(controllers))
                )
            app = parent / "app"
            app.mkdir()
            if limited and "memory" in controllers:
                (app / "memory.max").write_text(str(384 * MIB))
                (app / "memory.swap.max").write_text("0")
            self.limits = {
                k: (app / k).read_text().strip()
                for k in ("memory.max", "memory.swap.max")
                if (app / k).is_file()
            }
            if limited and self.limits != {
                "memory.max": str(384 * MIB),
                "memory.swap.max": "0",
            }:
                self.issue = "Delegation unavailable: kernel cannot apply the requested memory and swap limits"
            self.app, self.observer = app, observer
        except OSError as exc:
            self.issue = f"Delegation unavailable: {exc.strerror}"

    def enroll_child(self) -> None:
        """Charge the terminal and all future descendants to the same measured group before exec."""
        if self.app is not None:
            (self.app / "cgroup.procs").write_text(str(os.getpid()))

    def remaining(self) -> int | None:
        """Count surviving product processes after a normal terminal exit."""
        return (
            len((self.app / "cgroup.procs").read_text().splitlines())
            if self.app
            else None
        )

    def phase_counter(self) -> TextIO | None:
        """Reset a private peak window when supported. Older kernels expose a read-only peak."""
        if self.app is None:
            return None
        try:
            fd = os.open(self.app / "memory.peak", os.O_RDWR)
        except OSError:
            return None
        try:
            os.write(fd, b"0")
        except OSError:
            os.close(fd)
            return None
        return os.fdopen(fd, "r")

    def cleanup(self) -> None:
        """Stop descendants in this run's app leaf, including helpers that changed process groups."""
        if self.app is not None and self.remaining():
            (self.app / "cgroup.kill").write_text("1")

    def sample(self, since: float) -> Sample:
        """Collect group-wide counters and host headroom in one timestamped observation."""
        app = self.app
        return {
            "elapsed_s": round(time.monotonic() - since, 4),
            "app_bytes": counter(app / "memory.current") if app else None,
            "app_pss_kib": group_pss(app) if app and not self.limits else None,
            "peak_bytes": counter(app / "memory.peak") if app else None,
            "swap_bytes": counter(app / "memory.swap.current") if app else None,
            "oom": keyed(app / "memory.events", "oom") if app else None,
            "cpu_us": keyed(app / "cpu.stat", "usage_usec") if app else None,
            "mem_available_kib": keyed(Path("/proc/meminfo"), "MemAvailable"),
            "collector_bytes": counter(self.observer / "memory.current")
            if self.observer
            else None,
            "collector_maxrss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "temp_millic": counter(Path("/sys/class/thermal/thermal_zone0/temp")),
            "cpu_khz": counter(
                Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
            ),
        }


def throttled() -> int | None:
    """Collect Raspberry Pi firmware condition bits, including undervoltage and its history."""
    try:
        result = subprocess.run(
            ["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2
        )
        return (
            int(result.stdout.strip().split("=")[1], 16)
            if result.returncode == 0
            else None
        )
    except (OSError, IndexError, ValueError, subprocess.TimeoutExpired):
        return None
