"""Alternate base and candidate executions while preserving each revision's report files."""

import os
import subprocess
import uuid
from pathlib import Path

from benchkit.catalog import ROOT, catalog


def paired_runs(case: str, profile: str, audio: str, output: Path) -> int:
    """Use the same collector and runtime for both checkouts, alternating which build runs first."""
    if case not in catalog():
        raise ValueError("Select a registered CASE")
    if os.getenv("STARTUP") == "post-reboot":
        raise ValueError("Collect post-reboot pairs across independent boots")
    manifests = {k: os.getenv(k + "_RELEASE") for k in ("BASE", "CANDIDATE")}
    if bool(manifests["BASE"]) != bool(manifests["CANDIDATE"]) or os.getenv(
        "BENCH_RELEASE"
    ):
        raise ValueError(
            "For paired prebuilt runs, set both BASE_RELEASE and CANDIDATE_RELEASE"
        )
    paths = {
        k: Path(os.environ.get(k + "_TREE") or ROOT).resolve(strict=True)
        for k in ("BASE", "CANDIDATE")
    }
    count = int(os.getenv("PAIRS") or "1")
    if count < 1:
        raise ValueError("PAIRS must be positive")
    dest = output / ("pairs-" + uuid.uuid4().hex[:12])
    print(
        f"Paired report sets: BASE={dest / 'base'} CANDIDATE={dest / 'candidate'}",
        flush=True,
    )
    for index in range(count):
        for arm in ("BASE", "CANDIDATE") if index % 2 == 0 else ("CANDIDATE", "BASE"):
            env = os.environ.copy()
            if manifest := manifests[arm]:
                env["BENCH_RELEASE"] = str(Path(manifest).resolve(strict=True))
            result = subprocess.run(
                [
                    "bash",
                    str(ROOT / "scripts/bench.sh"),
                    "run",
                    "--case",
                    case,
                    "--profile",
                    profile,
                    "--audio",
                    audio,
                    "--tree",
                    str(paths[arm]),
                    "--output",
                    str(dest / arm.lower()),
                ],
                cwd=ROOT,
                env=env,
            )
            if result.returncode:
                return result.returncode
    return 0
