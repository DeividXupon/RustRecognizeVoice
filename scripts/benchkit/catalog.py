"""Versioned Linux workloads, units and public reference assets."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "benchmarks/fixtures"
FIXTURES = {
    "wake.s16le": "d7c253ad8b08161a67587ac9c9c054d333029244473b3e997e1114f75c8e520d",
    "command.s16le": "d934695ff3421b64d1f8954a75aedf15eef611d0671970797e7d1ccd916abae7",
}
MIB = 1024**2
BUDGETS = {"idle_peak_mib": 256.0, "turn_peak_mib": 384.0}
UNITS = {
    "ready_ms": "ms",
    "app_peak_mib": "MiB",
    "sampled_pss_mib": "MiB",
    "installation_mib": "MiB",
    "idle_peak_mib": "MiB",
    "turn_peak_mib": "MiB",
    "cpu_cores": "busy cores",
    "frame_gap_ms": "ms",
    "late_frames": "frames",
    "lost_frames": "frames",
    "speech_to_play_ms": "ms",
    "speech_to_stt_ms": "ms",
    "stt_to_route_ms": "ms",
    "route_to_commit_ms": "ms",
    "commit_to_play_ms": "ms",
    "memory_growth_mib": "MiB",
    "interrupt_ms": "ms",
}
CASES = ("startup", "idle", "turn", "soak")
PROFILES = ("local", "smoke", "pi3bplus", "pi3bplus-384")


@dataclass(frozen=True)
class Workload:
    """Link one executable case to the production owner and required measurements."""

    key: str
    owner: str
    behavior: str
    source: str
    metrics: tuple[str, ...]


def catalog() -> dict[str, Workload]:
    """Reject unimplemented cases, missing owners, goals without units and unregistered workloads."""
    raw = tomllib.loads((ROOT / "benchmarks/voice.toml").read_text())
    module = raw.pop("module")
    if module["name"] != "voice" or set(raw) != set(CASES):
        raise ValueError("Voice catalog must match the implemented workloads")
    result = {}
    for name, row in raw.items():
        case = Workload(
            "voice." + name,
            row["owner"],
            row["behavior"],
            module["source"],
            tuple(row["metrics"]),
        )
        if (
            not (ROOT / case.owner).is_file()
            or not case.behavior
            or not case.metrics
            or set(case.metrics) - UNITS.keys()
        ):
            raise ValueError(f"Invalid owner, expectation or units for {case.key}")
        result[case.key] = case
    return result


def digest(path: Path) -> str:
    """Hash an artifact incrementally to bound memory on a Pi."""
    with path.open("rb") as data:
        return hashlib.file_digest(data, "sha256").hexdigest()
