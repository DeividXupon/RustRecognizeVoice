"""Acceptance criteria for auditable, reproducible test selection."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from testkit.catalog import behavior
from testkit.validation import validate_source
from tests.support import CHECKOUT


class CatalogTests(unittest.TestCase):
    """Exercise the evidence and selection rules used by contributors and CI."""

    def test_incomplete_catalog_fails_native_discovery(self) -> None:
        """Given a suite with multiple discoverable unittest methods,
        When CI requests a catalog containing only one method from that suite,
        Then it reports the missing cases and exits unsuccessfully.

        Source: docs/engineering/testing.md#test-boundaries
        """
        method = f"{__name__}.CatalogTests.test_missing_source_anchor_is_rejected"
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "selection.json").write_text(
                json.dumps({method: "reproduce"})
            )
            child = subprocess.run(
                [sys.executable, str(CHECKOUT / "scripts/test-backend.py"), method],
                cwd=CHECKOUT,
                env={
                    **os.environ,
                    "XUPON_TEST_REPORT": temp,
                    "XUPON_VERIFY_DISCOVERY": "1",
                },
                capture_output=True,
                text=True,
            )
        self.assertNotEqual(child.returncode, 0)
        self.assertIn("test_scenario_requires_all_behavior_clauses", child.stderr)

    def test_missing_source_anchor_is_rejected(self) -> None:
        """Given a product guide containing the approved heading,
        When a scenario points to another heading in the same file,
        Then validation fails and the correct versioned heading still resolves.

        Source: docs/engineering/testing.md#behavior-and-evidence
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "guide.md").write_text("# Approved rule\n")
            validate_source("guide.md#approved-rule", root)
            with self.assertRaisesRegex(ValueError, "missing-rule"):
                validate_source("guide.md#missing-rule", root)

    def test_scenario_requires_all_behavior_clauses(self) -> None:
        """Given a case that cites a source but omits its observable outcome,
        When the test catalog reads its documentation,
        Then the missing expectation is rejected at the test location.

        Source: docs/engineering/testing.md#behavior-and-evidence
        """
        with self.assertRaisesRegex(ValueError, "example.py:10"):
            behavior(
                "Given an event\nWhen it expires\nSource: guide.md", "example.py:10"
            )
