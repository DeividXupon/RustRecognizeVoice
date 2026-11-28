"""Verify per-case diagnostics when a shared unittest fixture prevents execution."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from testkit.results import run_unittest


class ReportTests(unittest.TestCase):
    """Exercise the same result writer used by selected cases and CI."""

    def test_class_fixture_reports_affected_cases(self) -> None:
        """Given two selected cases and a shared fixture that fails or skips the second,
        When unittest writes its summary,
        Then each case has its own outcome and reproduction command.

        Source: docs/engineering/testing.md#test-diagnostics
        """

        class Ready(unittest.TestCase):
            """A sibling suite whose outcome must remain independent."""

            def runTest(self) -> None:
                """Finish normally."""

        class Blocked(Ready):
            """A fixture whose exception prevents its case from starting."""

            @classmethod
            def setUpClass(cls) -> None:
                """Raise the fixture outcome selected by the surrounding scenario."""
                raise problem

        commands = {Ready().id(): "run ready", Blocked().id(): "run blocked"}
        for problem, expected in (
            (ValueError("broken"), "failed"),
            (unittest.SkipTest("missing"), "skipped"),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                with redirect_stdout(io.StringIO()):
                    result = run_unittest(
                        unittest.TestSuite([Ready(), Blocked()]), Path(tmp), commands
                    )
                rows = json.loads((Path(tmp) / "summary.json").read_text())["cases"]
                self.assertEqual(result, int(expected == "failed"))
                self.assertEqual(
                    {(row["test"], row["status"], row["command"]) for row in rows},
                    {
                        (Ready().id(), "passed", "run ready"),
                        (Blocked().id(), expected, "run blocked"),
                    },
                )
