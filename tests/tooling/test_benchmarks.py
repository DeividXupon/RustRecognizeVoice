"""Exercise the public workload discovery and resource-reporting rules."""

import subprocess
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from tests.support import CHECKOUT
from benchkit.artifacts import Build
from benchkit.catalog import catalog, digest
from benchkit.report import COUNTERS, decode, new_report, save, stats


class BenchmarkTests(unittest.TestCase):
    """Protect the contributor-facing contract without launching a hardware workload."""

    def test_portable_release_checks_the_binary_after_transfer(self) -> None:
        """Given a release built on another machine and copied beside its manifest,
        When the target loads it offline and the executable later changes,
        Then the original revision is available and the mismatched digest is rejected.

        Source: docs/engineering/benchmarks.md#run-a-workload
        """
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "native-release"
            source.write_bytes(b"synthetic release")
            manifest = Build(source, "a" * 40, False, digest(source)).export(
                root / "target"
            )
            build = Build.read(manifest)
            self.assertEqual(build.commit, "a" * 40)
            build.verify()
            build.binary.write_bytes(b"another build")
            with self.assertRaisesRegex(ValueError, "manifest"):
                build.verify()

    def test_archived_board_run_needs_limits_and_clean_firmware_evidence(self) -> None:
        """Given an archived run that claims the 384 MiB board profile,
        When its firmware samples signal undervoltage or its cgroup limit is missing,
        Then the reader rejects the evidence before comparing it to another build.

        Source: docs/engineering/benchmarks.md#resource-budgets
        """
        case = catalog()["voice.startup"]
        report = new_report(case, "pi3bplus-384", "replay", "repeat")
        report.update(
            status="measured",
            behavior="passed",
            revision={"commit": "a" * 40, "binary_sha256": "b" * 64},
            environment={
                "host_id": "board",
                "arch": "aarch64",
                "board": "Raspberry Pi 3 Model B Plus Rev 1.3",
            },
            metrics={name: [1.0] for name in case.metrics},
        )
        report["samples"] = [
            {
                **dict.fromkeys(COUNTERS, 0),
                "elapsed_s": 1,
                "cpu_khz": 900000,
                "temp_millic": 42000,
                "collector_maxrss_kib": 8000,
            }
        ]
        observations = report["observations"]
        observations.update(
            remaining_processes=0,
            lost_frames=0,
            limits={"memory.max": "402653184", "memory.swap.max": "0"},
        )
        for readings in ([], [[0, 0], [1, 1]], [[0, 0], [1, 65536]]):
            observations["firmware"] = readings
            with self.assertRaisesRegex(ValueError, "firmware"):
                decode(report)
        observations.update(firmware=[[0, 0], [1, 0]], limits={})
        with self.assertRaisesRegex(ValueError, "verified 384"):
            decode(report)
        observations["limits"] = {"memory.max": "402653184", "memory.swap.max": "0"}
        self.assertEqual(decode(report)["status"], "measured")

    def test_lost_audio_cannot_claim_measured_performance(self) -> None:
        """Given a report that claims a successful listening run,
        When its own capture evidence records dropped frames,
        Then the report is ineligible for a performance comparison.

        Source: docs/engineering/benchmarks.md#resource-budgets
        """
        case = catalog()["voice.idle"]
        report = new_report(case, "smoke", "replay", "repeat")
        report.update(
            status="measured",
            behavior="passed",
            environment={"arch": "aarch64"},
            revision={"binary_sha256": "a" * 64},
            metrics={name: [1.0] for name in case.metrics},
        )
        with self.assertRaisesRegex(ValueError, "lost frames"):
            decode(report)

    def test_tail_statistics_require_enough_observations(self) -> None:
        """Given a short turn series and a longer frame series,
        When their summaries are calculated,
        Then the median is available for both and only the 100-sample series has p95.

        Source: docs/engineering/benchmarks.md#comparing-revisions
        """
        self.assertNotIn("p95", stats([1.0] * 99))
        self.assertEqual(stats(list(range(1, 101)))["p95"], 95)

    def test_inconclusive_run_preserves_diagnostics_without_passing_a_budget(
        self,
    ) -> None:
        """Given a listening run with partial memory evidence,
        When missing counters make the measurement inconclusive,
        Then its report keeps the observations and leaves the memory budget unmeasured.

        Source: docs/engineering/benchmarks.md#resource-budgets
        """
        report = new_report(catalog()["voice.idle"], "smoke", "replay", "repeat")
        report.update(behavior="passed", issues=["Unavailable counters: cpu_us"])
        report["metrics"]["idle_peak_mib"] = [100.0]
        with TemporaryDirectory() as temp, redirect_stdout(StringIO()):
            path = save(report, Path(temp))
            self.assertIn("unmeasured", path.with_name("summary.txt").read_text())
        self.assertEqual(report["budgets"]["idle_peak_mib"], "unmeasured")

    def test_agent_can_find_an_executable_voice_workload(self) -> None:
        """Given a contributor looking up the supported Linux voice workloads,
        When the public Make target lists the voice module,
        Then each case identifies its owner, expected behavior and scoped run command.

        Source: docs/engineering/benchmarks.md#workloads
        """
        result = subprocess.run(
            ["make", "bench-list", "MODULE=voice"],
            cwd=CHECKOUT,
            text=True,
            capture_output=True,
        )
        self.assertIn("make bench CASE=voice.idle PROFILE=pi3bplus", result.stdout)
        self.assertIn(
            "backend/xupon/voice_interaction/capture/frames.py", result.stdout
        )
        self.assertEqual(result.returncode, 0, result.stderr)
