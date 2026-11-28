"""Validate, summarize and persist raw observations for both people and automation."""

from __future__ import annotations

import json
import math
import statistics
import time
import uuid
from pathlib import Path
from typing import Literal, TypedDict, cast

from benchkit.catalog import (
    ASSETS,
    BUDGETS,
    FIXTURES,
    ROOT,
    UNITS,
    Workload,
    catalog,
    digest,
)
from benchkit.resources import Sample, firmware_issue, reference_board

COUNTERS = (
    "app_bytes",
    "peak_bytes",
    "swap_bytes",
    "oom",
    "cpu_us",
    "mem_available_kib",
    "collector_bytes",
)


class RunIdentity(TypedDict):
    """Identify the workload, build and environment that a comparison must match."""

    id: str
    time_ns: int
    case: str
    profile: str
    audio: str
    startup: str
    output_boundary: str
    revision: dict[str, object]
    environment: dict[str, object]
    status: Literal["measured", "failed", "inconclusive"]
    issues: list[str]


class Report(RunIdentity):
    """Raw evidence for one invocation, including partial data after a failure."""

    version: int
    behavior: Literal["passed", "failed", "not-run"]
    metrics: dict[str, list[float]]
    samples: list[Sample]
    observations: dict[str, object]
    disk_kib: dict[str, int]
    budgets: dict[str, str]
    command: str


def new_report(case: Workload, profile: str, audio: str, startup: str) -> Report:
    """Default to inconclusive until the actual workload and its required counters finish."""
    return Report(
        version=1,
        id=uuid.uuid4().hex,
        time_ns=time.time_ns(),
        case=case.key,
        profile=profile,
        audio=audio,
        startup=startup,
        output_boundary="software replay clock"
        if audio == "replay"
        else "system audio software",
        revision={},
        environment={},
        behavior="not-run",
        status="inconclusive",
        issues=[],
        metrics={},
        samples=[],
        observations={},
        disk_kib={},
        budgets={},
        command=f"make bench CASE={case.key} PROFILE={profile} AUDIO={audio} STARTUP={startup}",
    )


def stats(series: list[float]) -> dict[str, float]:
    """Suppress tail estimates for small samples and retain the observed worst case."""
    result = {"median": round(statistics.median(series), 4), "max": max(series)}
    if len(series) >= 100:
        result["p95"] = sorted(series)[math.ceil(len(series) * 0.95) - 1]
    return result


def validator() -> object:
    """Load the public versioned report schema only on catalog or report-validation paths."""
    return json.loads((ROOT / "benchmarks/report.schema.json").read_text())


def decode(raw: object) -> Report:
    """Reject malformed, contradictory or non-finite evidence before it can drive a comparison."""
    from jsonschema import Draft202012Validator

    failure = next(Draft202012Validator(validator()).iter_errors(raw), None)
    if failure:
        raise ValueError(
            f"Invalid benchmark report at {failure.json_path}: {failure.message}"
        )
    report = cast(Report, raw)
    required = catalog()[report["case"]].metrics
    for name, series in report["metrics"].items():
        if name not in UNITS or not all(math.isfinite(v) for v in series):
            raise ValueError(f"Unknown or non-finite metric {name}")
    if report["status"] == "measured":
        evidence = report["observations"]
        if any(report["metrics"].get("lost_frames", [])) or evidence.get("lost_frames"):
            raise ValueError("Measured run reported lost frames")
        if (
            report["behavior"] != "passed"
            or report["issues"]
            or set(required) - report["metrics"].keys()
            or not report["revision"].get("binary_sha256")
            or not report["revision"].get("commit")
            or not report["environment"].get("host_id")
        ):
            raise ValueError(
                "Measured report lacks completed behavior, build identity or required metrics"
            )
        if not report["samples"] or any(
            row.get(k) is None for row in report["samples"] for k in COUNTERS
        ):
            raise ValueError("Measured run lacks required kernel counters")
        if (
            any(row["oom"] for row in report["samples"])
            or evidence.get("remaining_processes") != 0
        ):
            raise ValueError(
                "Measured run recorded OOM or lacks clean process termination"
            )
        if report["profile"].startswith("pi3bplus"):
            host = report["environment"]
            if not reference_board(str(host.get("board")), str(host.get("arch"))):
                raise ValueError("Board identity does not match the requested profile")
            if issue := firmware_issue(evidence.get("firmware")):
                raise ValueError(issue)
            if any(
                row.get(k) is None
                for row in report["samples"]
                for k in ("cpu_khz", "temp_millic")
            ):
                raise ValueError(
                    "Measured board run lacks frequency or thermal evidence"
                )
        if report["profile"] == "pi3bplus-384" and evidence.get("limits") != {
            "memory.max": str(384 * 1024**2),
            "memory.swap.max": "0",
        }:
            raise ValueError(
                "Stress measurements require a verified 384 MiB limit and zero swap"
            )
    if (report["status"] == "failed") != (report["behavior"] == "failed"):
        raise ValueError("Inconsistent functional outcome")
    return report


def validate_contract() -> None:
    """Check catalog sources, committed fixture hashes and the output format without running a benchmark."""
    from jsonschema import Draft202012Validator
    from testkit.validation import validate_source

    Draft202012Validator.check_schema(validator())
    for case in catalog().values():
        validate_source(case.source)
        decode(new_report(case, "smoke", "replay", "repeat"))
    if any(digest(ASSETS / n) != h for n, h in FIXTURES.items()):
        raise ValueError("Reference audio differs from its registered digest")
    print("Validated four voice workloads, reference PCM and report schema v1.")


def save(report: Report, directory: Path) -> Path:
    """Store the raw data and a readable summary in an independent directory per invocation."""
    directory = directory / (str(report["time_ns"]) + "-" + report["id"][:8])
    directory.mkdir(parents=True, exist_ok=False)
    case = catalog()[report["case"]]
    for name, limit in BUDGETS.items():
        if name in case.metrics:
            series = report["metrics"].get(name)
            report["budgets"][name] = (
                ("exceeded" if max(series) > limit else "met")
                if series and report["status"] == "measured"
                else "unmeasured"
            )
    decode(report)
    path = directory / "report.json"
    temp = directory / "report.tmp"
    temp.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n")
    temp.replace(path)
    lines = [
        report["command"],
        f"Behavior {report['behavior']} | measurement {report['status']}",
        f"Output boundary: {report['output_boundary']}",
        *report["issues"],
    ]
    for name, series in report["metrics"].items():
        lines.append(f"{name} ({UNITS[name]}, n={len(series)}): {stats(series)}")
    lines.extend(
        f"{n} budget {BUDGETS[n]} MiB: {result}"
        for n, result in report["budgets"].items()
    )
    (directory / "summary.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines), f"\nReport: {path}", flush=True)
    return path
