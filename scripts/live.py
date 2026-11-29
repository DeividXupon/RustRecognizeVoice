"""List, execute and diagnose opt-in live and hardware contracts from the checkout."""

import argparse
import asyncio
import json
import os
import sys
import time

from livekit.catalog import CASES
from livekit.checks import Outcome
from livekit.hardware import HARDWARE, hardware
from livekit.runner import child, invoke, record, report


def main() -> int:
    """Keep hosted, local hardware and private worker entry points mutually exclusive."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=("list", "network", "hardware", "matrix", "worker", "setup-failure"),
    )
    parser.add_argument("selector", nargs="?", default=os.getenv("CASE", ""))
    args = parser.parse_args()
    if args.action == "matrix":
        print(
            json.dumps(
                {
                    "include": [
                        {"case": c.key, "account": c.account}
                        for c in CASES
                        if not c.local_only
                    ]
                }
            )
        )
        return 0
    if args.action == "list":
        for case in CASES:
            desc, source = case.evidence()
            needs = ", ".join(case.required) or (
                "local service" if case.account == "local" else "public endpoint"
            )
            if case.optional:
                needs += f" (optional: {', '.join(case.optional)})"
            print(
                f"make test-live CASE={case.key} ({case.seconds}s)\n  backend/xupon/adapters/{case.owner}\n  {desc}\n  {source}\n  Needs: {needs}"
            )
        for key, trial in HARDWARE.items():
            desc, source = trial.evidence()
            print(f"make test-hardware CASE={key}  {trial.hint}\n  {desc}\n  {source}")
        return 0
    rows: list[dict[str, object]] = []
    if args.action == "setup-failure":
        if args.selector not in {case.key for case in CASES}:
            parser.error("Unknown network selector")
        record(
            rows,
            args.selector,
            time.monotonic(),
            Outcome.configuration,
            "ci_setup",
            f"make test-live CASE={args.selector}",
        )
    elif args.action == "hardware":
        start = time.monotonic()
        try:
            outcome = hardware(args.selector, os.getenv("DEVICE", ""))
        except ValueError as error:
            parser.error(str(error))
        record(
            rows,
            args.selector,
            start,
            outcome,
            "hardware",
            f"make test-hardware CASE={args.selector} DEVICE=<selected>",
        )
    else:
        selected = [
            c
            for c in CASES
            if c.key == args.selector or (not args.selector and not c.local_only)
        ]
        if not selected or (args.action == "worker" and len(selected) != 1):
            parser.error("Select a network case from make test-live-list")
        if args.action == "worker":
            return asyncio.run(child(selected[0]))
        for case in selected:
            start = time.monotonic()
            outcome, stage = invoke(case)
            record(
                rows, case.key, start, outcome, stage, f"make test-live CASE={case.key}"
            )
    return report(rows)


if __name__ == "__main__":
    sys.exit(main())
