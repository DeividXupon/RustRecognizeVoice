#!/usr/bin/env python3
"""List behaviors or run a scoped regression from the repository root."""

import argparse
import os
import subprocess
import sys

from testkit.catalog import ROOT, catalog
from testkit.runners import execute
from testkit.validation import validate


def main() -> int:
    """Resolve explicit selectors and refuse ambiguous or empty requests."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "run", "e2e", "all", "validate"))
    parser.add_argument("--module", default=os.getenv("MODULE") or None)
    parser.add_argument("--case", default=os.getenv("CASE") or None)
    parser.add_argument("--flow", default=os.getenv("FLOW") or None)
    args = parser.parse_args()
    if args.action == "list" and not args.module and not (args.case or args.flow):
        print(
            "Modules:",
            ", ".join(p.stem for p in sorted((ROOT / "tests/catalog").glob("*.toml"))),
        )
        print("make test-list MODULE=<module>")
        return 0
    if args.action in {"all", "validate"}:
        cases = catalog()
        validate(cases)
        if args.action == "validate":
            print(
                f"Validated {len(cases)} test selectors, owners and behavior references."
            )
            return 0
        return execute(cases, verify_all=True)
    if args.action == "e2e" and args.flow and not (args.module or args.case):
        return execute(
            [
                c
                for c in catalog()
                if c.kind == "e2e" and c.key.split(".", 1)[1] == args.flow
            ]
        )
    if (
        args.action in {"list", "run"}
        and bool(args.module) != bool(args.case)
        and not args.flow
    ):
        cases = catalog(args.module or args.case.partition(".")[0])
        if args.case:
            cases = [c for c in cases if c.key == args.case]
        if args.action == "run":
            return execute(cases)
        if not cases:
            raise ValueError("Selection matched zero tests")
        for case in cases:
            print(
                f"{case.key}\n  {case.description}\n  Source: {case.source}\n  Owner: {case.owner}"
                f"\n  Test: {case.path}:{case.line}\n  Run: {case.command}\n"
            )
        return 0
    parser.error(
        "Specify exactly one MODULE or CASE for test, or one FLOW for test-e2e"
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
