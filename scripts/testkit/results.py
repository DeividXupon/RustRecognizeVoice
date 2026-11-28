"""Persist per-case outcomes outside the disposable household on success and failure."""

import json
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict

from testkit.catalog import ROOT


class Outcome(TypedDict):
    """Result for one selected case, including a command that reproduces it."""

    test: str
    status: str
    duration_s: float
    command: str


def report_dir() -> Path:
    """Give concurrent invocations independent persistent output directories."""
    parent = ROOT / "logs/tests"
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=parent))


def summary(path: Path, rows: list[Outcome], duration: float) -> None:
    """Retain explicit zero counts, elapsed wall time and exact reproduction commands."""
    counts = Counter({"passed": 0, "failed": 0, "skipped": 0})
    counts.update(row["status"] for row in rows)
    path.write_text(
        json.dumps(
            {"counts": counts, "duration_s": round(duration, 4), "cases": rows},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def case_ids(suite: unittest.TestSuite) -> Iterator[str]:
    """Flatten native discovery, including inherited methods and custom unittest loaders."""
    for entry in suite:
        if isinstance(entry, unittest.TestSuite):
            yield from case_ids(entry)
        else:
            yield entry.id()


def verified_suite(names: list[str]) -> unittest.TestSuite:
    """Compare the full catalog selection with unittest's actual cases before executing it."""
    modules = dict.fromkeys(name.rsplit(".", 2)[0] for name in names)
    suite = unittest.defaultTestLoader.loadTestsFromNames(list(modules))
    expected, discovered = Counter(names), Counter(case_ids(suite))
    if expected != discovered:
        raise ValueError(
            f"Catalog differs from unittest discovery. Missing from catalog: "
            f"{sorted((discovered - expected).elements())}. "
            f"Missing from unittest: {sorted((expected - discovered).elements())}"
        )
    return suite


class TimedResult(unittest.TextTestResult):
    """Include setup, teardown and subtest failures in the enclosing case's outcome."""

    rows: list[Outcome]
    commands: dict[str, str]

    def startTest(self, test: unittest.TestCase) -> None:
        """Record the monotonic start before any setup code runs."""
        super().startTest(test)
        self.started = time.monotonic()
        self.failures_before = (
            len(self.errors) + len(self.failures) + len(self.unexpectedSuccesses)
        )
        self.skips_before = len(self.skipped) + len(self.expectedFailures)

    def stopTest(self, test: unittest.TestCase) -> None:
        """Capture the final status after cleanup and all nested subtests."""
        super().stopTest(test)
        failures = len(self.errors) + len(self.failures) + len(self.unexpectedSuccesses)
        skips = len(self.skipped) + len(self.expectedFailures)
        status = (
            "failed"
            if failures > self.failures_before
            else "skipped"
            if skips > self.skips_before
            else "passed"
        )
        self.rows.append(
            Outcome(
                test=test.id(),
                status=status,
                duration_s=round(time.monotonic() - self.started, 4),
                command=self.commands.get(
                    test.id(), f".venv/bin/python scripts/test-backend.py {test.id()}"
                ),
            )
        )


def run_unittest(
    suite: unittest.TestSuite, dest: Path, commands: dict[str, str]
) -> int:
    """Run selected tests and preserve a diagnostic log including collection or fixture errors."""
    selected = list(case_ids(suite))
    if not selected:
        raise ValueError("selection matched zero tests")
    started = time.monotonic()
    rows: list[Outcome] = []

    class Runner(unittest.TextTestRunner):
        """Bind the exact selection and record timings using the runner's stream."""

        def _makeResult(self) -> TimedResult:
            """Construct one result per invocation so concurrent suites cannot share timings."""
            measured = TimedResult(self.stream, self.descriptions, self.verbosity)
            measured.rows, measured.commands = rows, commands
            return measured

    with (dest / "unittest.log").open("w", encoding="utf-8") as log:
        result = Runner(stream=log, verbosity=2).run(suite)
    # Shared fixtures run outside startTest/stopTest. Map their outcomes to the selected cases.
    by_id = {row["test"]: row for row in rows}
    for fixtures, status in ((result.skipped, "skipped"), (result.errors, "failed")):
        for entry, _ in fixtures:
            stage, _, owner = entry.id().partition(" (")
            if stage not in {
                "setUpClass",
                "tearDownClass",
                "setUpModule",
                "tearDownModule",
            }:
                continue
            prefix = owner.removesuffix(")") + "."
            for name in selected:
                if name.startswith(prefix):
                    row = by_id.setdefault(
                        name,
                        Outcome(
                            test=name,
                            status=status,
                            duration_s=0.0,
                            command=commands.get(
                                name, f".venv/bin/python scripts/test-backend.py {name}"
                            ),
                        ),
                    )
                    row["status"] = status
    outcomes = [by_id[name] for name in selected if name in by_id]
    summary(dest / "summary.json", outcomes, time.monotonic() - started)
    if not result.wasSuccessful():
        print((dest / "unittest.log").read_text(encoding="utf-8"))
    print(
        f"{len(outcomes)} tests, {len(result.failures)} failures, {len(result.errors)} errors. Report: {dest}"
    )
    return int(not result.wasSuccessful())
