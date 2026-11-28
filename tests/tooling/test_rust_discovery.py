"""Check that exact Rust selection includes all test executables reported by Cargo."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from testkit.catalog import ROOT, Case
from testkit.runners import run_rust


class RustDiscoveryTests(unittest.TestCase):
    """Use Cargo's public artifact and libtest list formats without compiling a fixture crate."""

    def test_secondary_harness_is_checked_and_can_run(self) -> None:
        """Given a crate with a unit test binary and a separate integration test binary,
        When CI compares its catalog with libtest discovery,
        Then an omitted integration case fails validation and a registered case runs in its own binary.

        Source: docs/engineering/testing.md#test-boundaries
        """
        sources = {
            "unit": "frontend/src/main.rs",
            "external": "frontend/tests/extra.rs",
        }
        executed = []

        def cargo_or_libtest(
            args: list[str | Path], **options: object
        ) -> subprocess.CompletedProcess[str]:
            """Expose two Cargo artifacts whose binaries recognize different exact case names."""
            binary = str(args[0])
            if binary == "cargo":
                stdout = "\n".join(
                    json.dumps(
                        {
                            "reason": "compiler-artifact",
                            "executable": name,
                            "profile": {"test": True},
                            "target": {"src_path": str(ROOT / source)},
                        }
                    )
                    for name, source in sources.items()
                )
            elif "--list" in args:
                stdout = f"{binary}_case: test\n"
            else:
                executed.append((binary, args[-1]))
                stdout = "running 1 test\n"
            return subprocess.CompletedProcess(args, 0, stdout=stdout)

        cases = [
            Case(
                f"frontend.{name}",
                "frontend",
                Path(source),
                1,
                Path(source),
                f"{name}_case",
                "",
                "",
            )
            for name, source in sources.items()
        ]
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("subprocess.run", side_effect=cargo_or_libtest),
        ):
            with self.assertRaisesRegex(ValueError, "external_case"):
                run_rust(cases[:1], Path(temp), verify_all=True)
            self.assertEqual(run_rust(cases, Path(temp), verify_all=True), 0)
        self.assertEqual(
            executed, [("unit", "unit_case"), ("external", "external_case")]
        )
