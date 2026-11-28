"""Protect the evidence that can qualify a performance change on the reference board."""

import unittest

from benchkit.catalog import catalog
from benchkit.comparison import ComparisonRun, Pairs, decision, noise, summarize
from benchkit.report import new_report


def run_at(stamp: int, memory: float, revision: str) -> ComparisonRun:
    """Build independent deterministic observations for testing the decision rules."""
    case = catalog()["voice.idle"]
    report = new_report(case, "pi3bplus", "replay", "repeat")
    report.update(
        time_ns=stamp,
        status="measured",
        behavior="passed",
        environment={"arch": "aarch64", "board": "Raspberry Pi 3 Model B Plus Rev 1.3"},
        revision={"commit": revision, "binary_sha256": revision, "dirty": False},
    )
    report["metrics"] = {key: [0.0] for key in case.metrics}
    report["metrics"]["idle_peak_mib"] = [memory]
    return summarize(report)


def pairs(start: int, amount: int, delta: float, candidate: str) -> Pairs:
    """Alternate execution order while keeping per-arm chronology and measurements independent."""
    base, other = [], []
    for i in range(amount):
        first = start + 2 * i
        base.append(run_at(first + i % 2, 250, "base"))
        other.append(run_at(first + 1 - i % 2, 250 + delta, candidate))
    return Pairs(base, other)


class ComparisonTests(unittest.TestCase):
    """Keep timing noise and release budget decisions tied to comparable measurements."""

    def test_slowdown_requires_independent_confirmation(self) -> None:
        """Given ten baseline pairs whose maximum idle memory difference is 1 MiB,
        When a candidate consistently consumes 3 MiB more within the 256 MiB target,
        Then enforcement requests another run and blocks only when it confirms the increase.

        Source: docs/engineering/benchmarks.md#comparing-revisions
        """
        reference, candidate = pairs(1, 10, 1, "base"), pairs(21, 2, 3, "candidate")
        self.assertEqual(
            decision(candidate, reference, None, True)["verdict"], "needs-confirmation"
        )
        self.assertEqual(
            decision(candidate, reference, pairs(30, 1, 0, "candidate"), True)[
                "verdict"
            ],
            "passed",
        )
        self.assertEqual(
            decision(candidate, reference, pairs(30, 1, 3, "candidate"), True)[
                "verdict"
            ],
            "blocked",
        )
        with self.assertRaisesRegex(ValueError, "independent runs"):
            decision(candidate, reference, candidate, True)

    def test_memory_crossing_and_host_eligibility(self) -> None:
        """Given an idle baseline below 256 MiB on the reference board,
        When the candidate exceeds that budget or the hardware profile changes,
        Then enforcement blocks the crossing and rejects comparisons across different machines.

        Source: docs/engineering/benchmarks.md#resource-budgets
        """
        reference, candidate = pairs(1, 10, 1, "base"), pairs(21, 1, 8, "candidate")
        self.assertEqual(
            decision(candidate, reference, None, False)["verdict"], "advisory"
        )
        self.assertEqual(
            decision(candidate, reference, None, True)["budget_crossings"],
            ["idle_peak_mib"],
        )
        self.assertEqual(
            decision(candidate, reference, None, True)["verdict"], "blocked"
        )
        candidate.candidate[0]["environment"]["board"] = "another machine"
        with self.assertRaisesRegex(ValueError, "Incompatible environment"):
            decision(candidate, reference, None, True)

    def test_calibration_rejects_reused_or_unbalanced_runs(self) -> None:
        """Given an estimate of variability for one build,
        When fewer than ten pairs exist, a run is reused or execution order stays fixed,
        Then the calibration is rejected before it can influence a release.

        Source: docs/engineering/benchmarks.md#comparing-revisions
        """
        with self.assertRaisesRegex(ValueError, "ten"):
            noise(pairs(1, 9, 1, "base"))
        calibration = pairs(1, 10, 1, "base")
        calibration.candidate[1]["time_ns"], calibration.base[1]["time_ns"] = 4, 3
        with self.assertRaisesRegex(ValueError, "alternating"):
            noise(calibration)
        calibration.candidate[0] = calibration.base[0]
        with self.assertRaisesRegex(ValueError, "independent"):
            noise(calibration)
