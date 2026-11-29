"""List, execute and diagnose opt-in live and hardware contracts from the checkout."""

import argparse
import asyncio
import json
import os
import sys
import time

from livekit.catalog import CASES, Probe
from livekit.checks import Outcome
from livekit.hardware import HARDWARE, hardware
from livekit.runner import child, invoke, record, report


def ci_preflight(case: Probe) -> int:
    """Enable a hosted probe when its repository inputs are available."""
    hosted_names = {
        "GOOGLE_CLOUD_PROJECT": "XUPON_LIVE_GOOGLE_PROJECT",
        "ELEVENLABS_API_KEY": "XUPON_LIVE_ELEVENLABS_KEY",
        "XUPON_TTS_VOICE_ID": "XUPON_LIVE_VOICE_ID",
    }
    required = case.required
    if case.account == "google":
        # The auth action creates ADC after preflight.
        required = (
            "GOOGLE_CLOUD_PROJECT",
            "XUPON_LIVE_GOOGLE_WIF_PROVIDER",
            "XUPON_LIVE_GOOGLE_SERVICE_ACCOUNT",
        )
    missing = [
        hosted_names.get(name, name)
        for name in required
        if not os.getenv(name, "").strip()
    ]
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"ready={'false' if missing else 'true'}", file=out)
    if not missing:
        return 0

    rows: list[dict[str, object]] = []
    record(
        rows,
        case.key,
        time.monotonic(),
        "skipped",
        "ci_setup",
        f"make test-live CASE={case.key}",
        missing=missing,
    )
    return report(rows)


def main() -> int:
    """Keep hosted, local hardware and private worker entry points mutually exclusive."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "list",
            "network",
            "hardware",
            "matrix",
            "worker",
            "ci-preflight",
            "setup-failure",
        ),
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
        local_needs = {
            "local": "local service",
            "local_model": "local model (downloaded automatically)",
        }
        for case in CASES:
            desc, source = case.evidence()
            needs = ", ".join(case.required) or local_needs.get(
                case.account, "public endpoint"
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
    if args.action in {"ci-preflight", "setup-failure"}:
        hosted_case = next(
            (c for c in CASES if c.key == args.selector and not c.local_only), None
        )
        if hosted_case is None:
            parser.error("Unknown hosted network selector")
        if args.action == "ci-preflight":
            return ci_preflight(hosted_case)
        record(
            rows,
            hosted_case.key,
            time.monotonic(),
            Outcome.configuration,
            "ci_setup",
            f"make test-live CASE={hosted_case.key}",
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
