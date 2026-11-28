#!/usr/bin/env python3
"""List, run and compare offline Linux workloads from a shared CLI and Make interface."""

import argparse
import os
import sys
from pathlib import Path

from benchkit.catalog import PROFILES, ROOT, catalog


def main() -> int:
    """Resolve explicit workload selections and keep discovery independent of audio and Cargo."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("list", "build", "run", "validate", "compare", "calibrate", "pair"),
    )
    parser.add_argument("--scope", default="")
    parser.add_argument("--case", default=os.getenv("CASE") or "")
    parser.add_argument(
        "--profile", choices=PROFILES, default=os.getenv("PROFILE") or "local"
    )
    parser.add_argument(
        "--audio",
        choices=("replay", "physical"),
        default=os.getenv("AUDIO") or "replay",
    )
    parser.add_argument("--tree", type=Path, default=ROOT)
    parser.add_argument(
        "--output", type=Path, default=os.getenv("OUTPUT") or ROOT / "logs/benchmarks"
    )
    args = parser.parse_args()
    if args.profile not in PROFILES or args.audio not in ("replay", "physical"):
        parser.error("Choose a listed PROFILE and AUDIO=replay or physical")
    cases = catalog()
    if args.action == "list":
        if os.getenv("MODULE") not in (None, "", "voice"):
            parser.error("Unknown benchmark module")
        for case in cases.values():
            print(
                f"{case.key}\n  {case.behavior}\n  Owner: {case.owner}\n  Source: {case.source}"
                f"\n  Metrics: {', '.join(case.metrics)}\n  Run: make bench CASE={case.key} PROFILE=pi3bplus\n"
            )
        return 0
    if args.action == "build":
        from benchkit.artifacts import release

        build = release(
            args.tree.resolve(), prebuilt=False, target=os.getenv("TARGET") or ""
        )
        dest = os.getenv("DEST")
        print(build.export(Path(dest)) if dest else build.binary)
        return 0
    if args.action == "validate":
        from benchkit.report import validate_contract

        validate_contract()
        return 0
    if args.action == "run":
        from benchkit.run import run

        if args.case not in cases:
            parser.error("Select one known CASE from make bench-list")
        return run(
            cases[args.case],
            args.profile,
            args.audio,
            args.tree.resolve(),
            args.output.resolve(),
            args.scope,
        )
    if args.action == "pair":
        from benchkit.pairs import paired_runs

        return paired_runs(args.case, args.profile, args.audio, args.output.resolve())
    from benchkit.comparison import compare_files

    return compare_files(args.action)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
