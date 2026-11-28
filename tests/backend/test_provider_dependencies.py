"""Keep swappable speech and language providers outside application logic."""

import ast
from pathlib import Path
import unittest

BACKEND = Path(__file__).resolve().parents[2] / "backend/xupon"
VENDOR_MODULES = ("elevenlabs", "google", "xupon.adapters", "xupon.bootstrap.providers")


class DependencyDirectionTests(unittest.TestCase):
    def test_features_and_turns_do_not_import_cloud_providers(self):
        for directory in ("conversation", "voice_interaction", "features"):
            for path in sorted((BACKEND / directory).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        names = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        names = [f"{node.module}.{alias.name}" for alias in node.names]
                    else:
                        continue
                    for name in names:
                        for prefix in VENDOR_MODULES:
                            if name == prefix or name.startswith(prefix + "."):
                                self.fail(f"{path.relative_to(BACKEND)}:{node.lineno} imports {name}. "
                                          "Pass the provider into the feature at startup.")
