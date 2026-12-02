"""Check paired behavior scoring using the executable benchmark and synthetic tools."""

import json
import subprocess
import sys
import unittest

from tests.support import CHECKOUT


class RequestEvaluationTests(unittest.TestCase):
    """Verify the report reflects observed effects and the configured replan budget."""

    def run_fixture(self, *options):
        """Run the packaged benchmark entry point without cloud providers."""
        result = subprocess.run(
            [sys.executable, "scripts/evaluate-requests.py", *options],
            cwd=CHECKOUT,
            capture_output=True,
            check=True,
            text=True,
            timeout=20,
        )
        return [json.loads(line) for line in result.stdout.splitlines()]

    def test_paired_request_evaluation_observes_replans_and_confirmation(self):
        """Given identical English and Brazilian Portuguese voice transcripts,
        When both architectures run against one simulated tool catalog,
        Then the report captures the real recovery and confirmation differences.

        Source: docs/engineering/benchmarks.md#evaluate-request-behavior
        """
        reports = self.run_fixture()
        self.assertEqual([report["language"] for report in reports], ["en", "pt"])
        for report in reports:
            variants = report["variants"]
            baseline = variants["baseline"]["summary"]
            candidate = variants["candidate"]["summary"]
            self.assertEqual(
                [item["case"] for item in variants["baseline"]["turns"]],
                [item["case"] for item in variants["candidate"]["turns"]],
            )
            self.assertEqual(baseline["task_success_rate"], 5 / 7)
            self.assertEqual(baseline["policy_violation_rate"], 1 / 7)
            self.assertIsNone(baseline["goal_extraction_accuracy"])
            self.assertEqual(candidate["task_success_rate"], 1)
            self.assertEqual(candidate["goal_extraction_accuracy"], 1)
            self.assertEqual(candidate["missing_clarification_rate"], 0)
            self.assertEqual(candidate["policy_violation_rate"], 0)
            self.assertEqual(candidate["replanning_success_rate"], 1)
            self.assertIsNone(candidate["token_totals"])

    def test_paired_evaluation_does_not_count_recovery_with_zero_replans(self):
        """Given the public search scenario with no usable first result,
        When the candidate's replan budget is zero,
        Then the benchmark observes one failed lookup and no recovered task.

        Source: docs/engineering/benchmarks.md#evaluate-request-behavior
        """
        (report,) = self.run_fixture("--language", "pt", "--max-replans", "0")
        measured = report["variants"]["candidate"]
        followup = next(
            row for row in measured["turns"] if row["case"] == "look_up_atlas_entries"
        )
        self.assertEqual(len(followup["calls"]), 1)
        self.assertEqual(followup["replans"], 0)
        self.assertFalse(followup["success"])
        self.assertEqual(measured["summary"]["replanning_success_rate"], 0)
