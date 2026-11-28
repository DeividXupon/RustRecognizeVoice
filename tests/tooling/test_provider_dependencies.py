"""Exercise the architecture rules that guard the provider and process boundaries."""

from tests.support import CHECKOUT
import runpy
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = CHECKOUT

CHECKS = runpy.run_path(str(ROOT / "scripts/check-architecture.py"))


class DependencyDirectionTests(unittest.TestCase):
    """Verify diagnostics against the checkout and fixtures with intentional violations."""

    def test_features_and_turns_do_not_import_cloud_providers(self) -> None:
        """Given the repository's architecture contract,
        When feature and turn dependencies are inspected,
        Then cloud provider imports stay outside business features.

        The checked-in application must depend on contracts and providers must have an owner.

        Source: docs/architecture.md#automated-checks
        """
        self.assertEqual(CHECKS["check_backend"](ROOT), [])
        self.assertEqual(CHECKS["check_processes"](ROOT), [])

    def test_relative_and_local_imports_cannot_bypass_provider_boundaries(self) -> None:
        """Given the repository's architecture contract,
        When a fixture hides a forbidden dependency in a local or relative import,
        Then the architecture check still detects it.

        Recognize relative imports, aliases and imports inside functions.

        Source: docs/architecture.md#automated-checks
        """
        with TemporaryDirectory() as directory:
            root = Path(directory)
            feature = root / "backend/xupon/features/example"
            feature.mkdir(parents=True)
            (feature / "logic.py").write_text(
                "from ... import adapters as direct\n"
                "from xupon.bootstrap import router as factory\n"
                "from ...bootstrap import regional\n"
                "def fetch():\n"
                "    import httpx as transport\n",
                encoding="utf-8",
            )
            misplaced = root / "backend/xupon/adapters/stt/provider.py"
            misplaced.parent.mkdir(parents=True)
            misplaced.touch()

            findings = CHECKS["check_backend"](root)
            self.assertEqual(len(findings), 4)
            self.assertIn(":1 imports xupon.adapters", findings[0])
            self.assertIn(":2 imports xupon.bootstrap.router", findings[1])
            self.assertIn(":5 imports httpx", findings[2])
            self.assertIn("adapters/stt/provider.py:", findings[3])

    def test_target_dependencies_cannot_link_separate_processes(self) -> None:
        """Given the repository's architecture contract,
        When a target-specific Cargo dependency links the separate processes,
        Then the dependency check rejects the link.

        Catch target-specific aliases and workspace paths while allowing shared libraries.

        Source: docs/architecture.md#automated-checks
        """
        with TemporaryDirectory() as directory:
            root = Path(directory)
            frontend = root / "frontend"
            frontend.mkdir()
            audio_host = root / "native/audio-host"
            audio_host.mkdir(parents=True)
            (root / "Cargo.toml").write_text(
                '[workspace]\nmembers = ["frontend"]\n', encoding="utf-8"
            )
            (frontend / "Cargo.toml").write_text(
                '[target."cfg(windows)".dev-dependencies]\n'
                'audio = { package = "xupon-audio-host", path = "../native/audio-host" }\n'
                '[dependencies]\nshared = { path = "../shared" }\n',
                encoding="utf-8",
            )
            (audio_host / "Cargo.toml").write_text(
                '[workspace.dependencies]\nterminal = { package = "xupon", path = "../../frontend" }\n'
                "[build-dependencies]\nterminal.workspace = true\n",
                encoding="utf-8",
            )

            findings = CHECKS["check_processes"](root)
            self.assertEqual(len(findings), 2)
            self.assertIn("frontend/Cargo.toml declares audio", findings[0])
            self.assertIn("native/audio-host/Cargo.toml declares terminal", findings[1])
