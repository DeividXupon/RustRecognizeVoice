"""Compare matched measurements, estimate same-build noise and confirm release regressions."""

from __future__ import annotations

import json
import os
import statistics
import uuid
from dataclasses import dataclass
from pathlib import Path

from benchkit.catalog import BUDGETS, ROOT, catalog
from benchkit.report import Report, RunIdentity, decode, stats
from benchkit.resources import reference_board


def input_path(name: str) -> Path:
    """Require an explicit report, report directory or calibration file."""
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Specify {name}")
    return Path(value).resolve(strict=True)


class ComparisonRun(RunIdentity):
    """Retain per-metric summaries so a Pi can compare many long soak reports in bounded memory."""

    summaries: dict[str, dict[str, float]]


def summarize(report: Report) -> ComparisonRun:
    """Release raw event and kernel sample arrays after validating each individual file."""
    return ComparisonRun(
        id=report["id"],
        time_ns=report["time_ns"],
        case=report["case"],
        profile=report["profile"],
        audio=report["audio"],
        startup=report["startup"],
        output_boundary=report["output_boundary"],
        revision=report["revision"],
        environment=report["environment"],
        status=report["status"],
        issues=report["issues"],
        summaries={name: stats(values) for name, values in report["metrics"].items()},
    )


def read_reports(path: Path) -> list[ComparisonRun]:
    """Read public reports chronologically, rejecting incomplete or mixed artifacts."""
    files = list(path.rglob("report.json")) if path.is_dir() else [path]
    if not files:
        raise ValueError(f"Selection contains no benchmark reports: {path}")
    return sorted(
        (summarize(decode(json.loads(p.read_text()))) for p in files),
        key=lambda r: r["time_ns"],
    )


def compatible(a: ComparisonRun, b: ComparisonRun) -> None:
    """Only compare complete workloads with the same board, models, timing boundaries and harness."""
    for r in (a, b):
        if r["status"] != "measured":
            raise ValueError(f"{r['id']} is {r['status']}: {r['issues']}")
    for key in (
        "case",
        "profile",
        "audio",
        "startup",
        "environment",
        "output_boundary",
    ):
        if a.get(key) != b.get(key):
            raise ValueError(
                f"Incompatible {key}: rerun both revisions under identical conditions"
            )


@dataclass
class Pairs:
    """Matched per-revision observations, in alternating execution order."""

    base: list[ComparisonRun]
    candidate: list[ComparisonRun]

    def validate(self, *, calibration: bool = False) -> None:
        """Detect reused evidence, mixed revisions, insufficient calibration and scheduling bias."""
        if not self.base or len(self.base) != len(self.candidate):
            raise ValueError("Expected equally sized, nonempty paired report sets")
        if len(self.ids()) != 2 * len(self.base):
            raise ValueError("Each comparison requires independent runs")
        if calibration and len(self.base) < 10:
            raise ValueError("Calibration requires at least ten same-revision pairs")
        prior_end, prior_order = 0, None
        for a, b in zip(self.base, self.candidate, strict=True):
            compatible(self.base[0], a)
            compatible(a, b)
            if (
                a["revision"] != self.base[0]["revision"]
                or b["revision"] != self.candidate[0]["revision"]
            ):
                raise ValueError("Mixed builds within a comparison arm")
            if calibration and a["revision"] != b["revision"]:
                raise ValueError(
                    "A/A calibration requires the same revision and binary"
                )
            order = a["time_ns"] < b["time_ns"]
            if (
                a["time_ns"] == b["time_ns"]
                or min(a["time_ns"], b["time_ns"]) <= prior_end
                or prior_order == order
            ):
                raise ValueError("Use alternating, consecutive A/B pairs")
            prior_end = max(a["time_ns"], b["time_ns"])
            prior_order = order

    def ids(self) -> set[str]:
        """Identify the underlying observations for independent confirmation."""
        return {r["id"] for r in self.base + self.candidate}

    def deltas(self) -> dict[str, list[float]]:
        """Compare per-run statistics in native units so near-zero baselines remain meaningful."""
        names = catalog()[self.base[0]["case"]].metrics
        result: dict[str, list[float]] = {n: [] for n in names}
        for a, b in zip(self.base, self.candidate, strict=True):
            for name in names:
                left, right = (r["summaries"][name] for r in (a, b))
                field = (
                    "p95"
                    if name == "frame_gap_ms" and "p95" in left and "p95" in right
                    else "median"
                )
                result[name].append(round(right[field] - left[field], 5))
        return result

    def crossed(self) -> list[str]:
        """Flag a previously met capacity budget that a candidate observation exceeded."""
        return [
            n
            for n, limit in BUDGETS.items()
            if n in catalog()[self.base[0]["case"]].metrics
            and all(r["summaries"][n]["max"] <= limit for r in self.base)
            and any(r["summaries"][n]["max"] > limit for r in self.candidate)
        ]


def noise(calibration: Pairs) -> dict[str, float]:
    """Use the largest observed absolute A/A difference as the initial per-metric noise envelope."""
    calibration.validate(calibration=True)
    return {n: max(map(abs, v)) for n, v in calibration.deltas().items()}


def decision(
    pair: Pairs, reference: Pairs | None, confirmation: Pairs | None, enforce: bool
) -> dict[str, object]:
    """Advisory by default. Enforced promotion needs qualified calibrated Pi evidence."""
    pair.validate()
    delta = {n: round(statistics.median(v), 5) for n, v in pair.deltas().items()}
    crossed = pair.crossed()
    result: dict[str, object] = {
        "pairs": len(pair.base),
        "case": pair.base[0]["case"],
        "profile": pair.base[0]["profile"],
        "audio": pair.base[0]["audio"],
        "base_runs": [r["id"] for r in pair.base],
        "candidate_runs": [r["id"] for r in pair.candidate],
        "base": pair.base[0]["revision"],
        "candidate": pair.candidate[0]["revision"],
        "median_paired_delta": delta,
        "budget_crossings": crossed,
        "verdict": "advisory",
    }
    if reference is None:
        if enforce:
            raise ValueError("Enforcement requires a compatible A/A calibration")
        result["calibration"] = "pending"
        return result
    envelope = noise(reference)
    result["calibration_runs"] = sorted(reference.ids())
    compatible(reference.base[0], pair.base[0])
    if reference.base[0]["revision"] != pair.base[0]["revision"]:
        raise ValueError("Calibrate with the same baseline build as the comparison")
    if pair.ids() & reference.ids():
        raise ValueError("Calibration cannot reuse the evaluated measurements")
    worse = {n for n, value in delta.items() if value > envelope[n]}
    result.update(noise=envelope, above_noise=sorted(worse))
    confirmed: set[str] = set()
    if confirmation is not None:
        confirmation.validate()
        compatible(pair.base[0], confirmation.base[0])
        if (
            pair.base[0]["revision"] != confirmation.base[0]["revision"]
            or pair.candidate[0]["revision"] != confirmation.candidate[0]["revision"]
        ):
            raise ValueError("Confirmation requires the same two builds")
        if confirmation.ids() & (pair.ids() | reference.ids()):
            raise ValueError("Confirmation must use independent runs")
        result["confirmation_runs"] = sorted(confirmation.ids())
        confirmed = worse & {
            n
            for n, v in confirmation.deltas().items()
            if statistics.median(v) > envelope[n]
        }
    result["confirmed_regressions"] = sorted(confirmed)
    if enforce:
        host = pair.base[0]["environment"]
        if pair.base[0]["profile"] not in (
            "pi3bplus",
            "pi3bplus-384",
        ) or not reference_board(str(host.get("board")), str(host.get("arch"))):
            raise ValueError("Release enforcement requires measured Pi 3 B+ reports")
        if pair.base[0]["revision"].get("dirty") or pair.candidate[0]["revision"].get(
            "dirty"
        ):
            raise ValueError(
                "Release enforcement requires clean, reproducible revisions"
            )
        if crossed or confirmed:
            result["verdict"] = "blocked"
        elif worse and confirmation is None:
            result["verdict"] = "needs-confirmation"
        else:
            result["verdict"] = "passed"
    return result


def compare_files(action: str) -> int:
    """Persist readable comparisons or a portable calibration manifest referencing the original reports."""
    left, right = input_path("BASE"), input_path("CANDIDATE")
    pair = Pairs(read_reports(left), read_reports(right))
    out = Path(os.getenv("OUTPUT") or ROOT / "logs/benchmarks") / uuid.uuid4().hex
    out.mkdir(parents=True, exist_ok=False)
    if action == "calibrate":
        value: dict[str, object] = {
            "version": 1,
            "pairs": len(pair.base),
            "noise": noise(pair),
            "base": os.path.relpath(left, out),
            "candidate": os.path.relpath(right, out),
        }
        filename = "calibration.json"
    else:
        ref = None
        if os.getenv("CALIBRATION"):
            path = input_path("CALIBRATION")
            data = json.loads(path.read_text())
            if (
                not isinstance(data, dict)
                or data.get("version") != 1
                or not all(isinstance(data.get(k), str) for k in ("base", "candidate"))
            ):
                raise ValueError("Invalid calibration manifest")
            ref = Pairs(
                read_reports(path.parent / data["base"]),
                read_reports(path.parent / data["candidate"]),
            )
        confirm = None
        if os.getenv("CONFIRM_BASE") or os.getenv("CONFIRM_CANDIDATE"):
            confirm = Pairs(
                read_reports(input_path("CONFIRM_BASE")),
                read_reports(input_path("CONFIRM_CANDIDATE")),
            )
        value = decision(pair, ref, confirm, os.getenv("ENFORCE") == "1")
        filename = "comparison.json"
    output = json.dumps(value, indent=2, allow_nan=False)
    (out / filename).write_text(output + "\n")
    print(output, f"\nReport: {out / filename}")
    return int(value.get("verdict") in ("blocked", "needs-confirmation"))
