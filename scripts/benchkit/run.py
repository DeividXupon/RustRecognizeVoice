"""Orchestrate one Linux release benchmark while keeping machine state and evidence isolated."""

from __future__ import annotations

import fcntl
import os
import platform
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from benchkit.artifacts import Build, release
from benchkit.catalog import BUDGETS, MIB, ROOT, Workload
from benchkit.installation import (
    environment,
    fingerprint,
    footprint,
    harness_stamp,
    prepare,
)
from benchkit.report import COUNTERS, Report, new_report, save
from benchkit.resources import (
    Groups,
    board_model,
    firmware_issue,
    reference_board,
    throttled,
)
from benchkit.terminal import Session
from benchkit.workloads import exercise


class Unavailable(ValueError):
    """A required platform condition is absent before the workload can be measured."""


def state_dir() -> Path:
    """Keep machine-wide run coordination private to the invoking user across checkouts."""
    state = (
        Path(os.getenv("XDG_RUNTIME_DIR") or tempfile.gettempdir())
        / f"xupon-bench-{os.getuid()}"
    )
    state.mkdir(mode=0o700, exist_ok=True)
    if (
        state.is_symlink()
        or state.stat().st_uid != os.getuid()
        or state.stat().st_mode & 0o077
    ):
        raise ValueError("Expected an owner-only benchmark state directory")
    return state


def boot_state(label: str) -> None:
    """Reserve the first observed start of this boot when the operator requests a cold trial."""
    if label not in ("repeat", "post-reboot"):
        raise ValueError("STARTUP must be repeat or post-reboot")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    marker = state_dir() / ("boot-" + boot)
    try:
        marker.touch(exist_ok=label == "repeat")
    except FileExistsError as exc:
        raise Unavailable("A benchmark has already run during this boot") from exc


def measure(
    case: Workload,
    report: Report,
    binary: Path,
    tree: Path,
    models: Path,
    groups: Groups,
) -> None:
    """Observe a real PTY run, preserving samples even when the worker fails or is killed."""
    with (
        tempfile.TemporaryDirectory(prefix="xupon-bench-") as home,
        tempfile.TemporaryDirectory(
            prefix="xupon-observe-",
            dir="/dev/shm" if os.access("/dev/shm", os.W_OK) else None,
        ) as trace,
    ):
        root, control = Path(home), Path(trace)
        prepare(root, tree, models)
        (control / "events").touch()
        env = environment(root, control, case.key, report["audio"])
        s = Session(binary, root, control, env, groups)
        try:
            exercise(s, case.key, report["profile"] == "smoke", report["metrics"])
            s.quit()
            report["metrics"]["lost_frames"] = [s.lost]
            if s.lost:
                raise RuntimeError("Capture lost frames before shutdown")
            report["behavior"] = "passed"
        finally:
            try:
                end = groups.sample(s.started)
                s.samples.append(end)
                report["samples"] = s.samples
                if s.on_pi:
                    end_time = end["elapsed_s"]
                    s.firmware.append((float(end_time or 0), throttled()))
                report["observations"].update(
                    phase_memory=s.phase_memory,
                    limits=groups.limits,
                    frames=s.sequence,
                    lost_frames=s.lost,
                    firmware=s.firmware,
                    remaining_processes=groups.remaining(),
                    events={k: v for k, v in s.events.items() if v},
                    clock_origin_s=s.started,
                )
                if (peak := end["peak_bytes"]) is not None:
                    report["metrics"]["app_peak_mib"] = [round(peak / MIB, 4)]
                observed_pss = [
                    v for row in s.samples if (v := row.get("app_pss_kib")) is not None
                ]
                if observed_pss:
                    report["metrics"]["sampled_pss_mib"] = [max(observed_pss) / 1024]
                if end["oom"]:
                    raise RuntimeError("Kernel reported OOM in the application cgroup")
                for name, budget in BUDGETS.items():
                    if (
                        name in case.metrics
                        and s.phase_memory
                        and int(s.phase_memory["lower_bytes"])
                        <= budget * MIB
                        < int(s.phase_memory["upper_bytes"])
                    ):
                        report["issues"].append(
                            "Phase peak straddles the memory budget on this kernel"
                        )
            finally:
                s.close()


def run(
    case: Workload, profile: str, audio: str, tree: Path, output: Path, scope: str
) -> int:
    """Return 1 on broken behavior, 2 on inconclusive board evidence and 0 on a valid smoke exercise."""
    with (state_dir() / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another benchmark is measuring this host") from exc
        return run_isolated(case, profile, audio, tree, output, scope)


def run_isolated(
    case: Workload, profile: str, audio: str, tree: Path, output: Path, scope: str
) -> int:
    """Measure one workload inside the held host lock and persist partial evidence on failure."""
    startup = os.getenv("STARTUP") or "repeat"
    if startup not in ("repeat", "post-reboot"):
        raise ValueError("Unknown startup condition")
    report = new_report(case, profile, audio, startup)
    groups = Groups(scope, profile == "pi3bplus-384")
    models = ROOT / "models"
    initial_harness = harness_stamp()
    build = None
    reference = profile.startswith("pi3bplus")
    try:
        if reference and not reference_board(board_model(), platform.machine()):
            raise Unavailable(
                "Profile requires a physical Raspberry Pi 3 B+ with 64-bit Linux"
            )
        if profile == "pi3bplus-384" and groups.limits != {
            "memory.max": str(384 * MIB),
            "memory.swap.max": "0",
        }:
            raise Unavailable(
                "Pi measurements require delegated CPU and memory controllers"
            )
        manifest = os.getenv("BENCH_RELEASE")
        if manifest:
            build = Build.read(Path(manifest))
            if startup == "post-reboot" and build.dirty:
                raise Unavailable("Post-reboot measurements require a clean release")
            if startup == "repeat":
                build.verify()
        else:
            build = release(tree, prebuilt=startup == "post-reboot")
        boot_state(startup)
        measure(case, report, build.binary, tree, models, groups)
    except Unavailable as error:
        report["issues"].append(str(error))
    except (
        ValueError,
        OSError,
        RuntimeError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        report["behavior"] = "failed"
        report["issues"].append(str(error))
    if build is not None:
        try:
            report["revision"], report["environment"] = fingerprint(
                tree, build, models, audio
            )
            report["disk_kib"] = footprint(build.binary, models)
            report["metrics"]["installation_mib"] = [
                round(sum(report["disk_kib"].values()) / 1024, 3)
            ]
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            report["behavior"] = "failed"
            report["issues"].append(str(error))
    if harness_stamp() != initial_harness:
        report["issues"].append("Benchmark sources changed during measurement")
    if groups.issue:
        report["issues"].append(groups.issue)
    missing = set(case.metrics) - report["metrics"].keys()
    if missing:
        report["issues"].append("Missing metrics: " + ", ".join(sorted(missing)))
    if report["samples"]:
        required = list(COUNTERS)
        if reference:
            required += ["cpu_khz", "temp_millic"]
            if issue := firmware_issue(report["observations"].get("firmware")):
                report["issues"].append(issue)
        if absent := [
            k for k in required if any(row[k] is None for row in report["samples"])
        ]:
            report["issues"].append("Unavailable counters: " + ", ".join(absent))
    if report["behavior"] == "failed":
        report["status"] = "failed"
    elif report["behavior"] == "passed" and not report["issues"]:
        report["status"] = "measured"
    save(report, output)
    if report["status"] == "failed":
        return 1
    functional_smoke = (
        profile == "smoke"
        and report["behavior"] == "passed"
        and missing.issubset(
            {
                "app_peak_mib",
                "turn_peak_mib",
                "idle_peak_mib",
                "cpu_cores",
                "memory_growth_mib",
            }
        )
        and all(
            issue.startswith(
                (
                    "No delegated cgroup",
                    "Delegation unavailable",
                    "Missing metrics:",
                    "Unavailable counters:",
                )
            )
            for issue in report["issues"]
        )
    )
    return 0 if report["status"] == "measured" or functional_smoke else 2
