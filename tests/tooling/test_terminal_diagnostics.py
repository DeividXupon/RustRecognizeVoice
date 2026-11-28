"""Check failure evidence against a real PTY using a few synthetic lines of output."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support.terminal import Terminal, household


class TerminalDiagnosticsTests(unittest.TestCase):
    """Use separate directories for test inputs and the persisted diagnostic bundle."""

    def test_temporal_failure_preserves_screen_video_and_worker_log(self) -> None:
        """Given a synthetic terminal that displays a marker and writes a worker log,
        When the expected transition never appears,
        Then its last screen, timed recording, event trace and log survive household cleanup.

        Source: docs/engineering/testing.md#test-diagnostics
        """
        with tempfile.TemporaryDirectory() as output:
            evidence = Path(output) / "artifacts"
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                env = household(root)
                (root / "logs").mkdir()
                (root / "logs/worker.log").write_text("fixture log")
                command = [
                    sys.executable,
                    "-u",
                    "-c",
                    "print('Synthetic frame'); input()",
                ]
                with self.assertRaisesRegex(AssertionError, "missing transition"):
                    with Terminal(command, env, evidence, video=True) as term:
                        term.shows("Synthetic frame")
                        term.until("missing transition", lambda: False, timeout=0.1)
            self.assertIn("missing transition", (evidence / "events.json").read_text())
            self.assertIn("Synthetic frame", (evidence / "screen.txt").read_text())
            self.assertEqual((evidence / "worker.log").read_text(), "fixture log")
            self.assertTrue(
                (evidence / "screen.png").read_bytes().startswith(b"\x89PNG")
            )
            self.assertIn(b"ftyp", (evidence / "screen.mp4").read_bytes()[:12])

    def test_diagnostic_error_preserves_the_original_assertion(self) -> None:
        """Given a terminal scenario and an unavailable image encoder,
        When a product assertion fails,
        Then the runner reports the original divergence and retains its text evidence.

        Source: docs/engineering/testing.md#test-diagnostics
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "tests.support.screen_capture.capture",
                side_effect=OSError("encoder missing"),
            ):
                with self.assertRaisesRegex(AssertionError, "device still playing"):
                    with Terminal(
                        [sys.executable, "-c", "input()"],
                        household(root),
                        root / "artifacts",
                    ):
                        raise AssertionError("device still playing")
            self.assertTrue((root / "artifacts/screen.txt").is_file())
