import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("setup_config", Path(__file__).resolve().parents[1] / "scripts/setup-config.py")
setup_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup_config)


class SetupConfigTests(unittest.TestCase):
    def test_initialization_creates_private_files_and_preserves_existing_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config"
            config.mkdir()
            (config / "cloud.example.json").write_text(json.dumps({"project_id": "seu-projeto-google"}))
            (config / "tts.example.json").write_text(json.dumps({"voice_id": "ConfigureSuaVoz"}))
            existing = config / "tts.json"
            existing.write_text('{"voice_id":"MinhaVozLocal"}')
            before = existing.read_bytes()
            created = setup_config.initialize(root)
            self.assertEqual(created, [config / "cloud.json"])
            self.assertEqual(created[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(existing.read_bytes(), before)
            self.assertEqual(setup_config.initialize(root), [])

    def test_invalid_example_does_not_create_a_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "config/cloud.example.json").write_text("invalid json")
            with self.assertRaises(ValueError):
                setup_config.initialize(root)
            self.assertFalse((root / "config/cloud.json").exists())


if __name__ == "__main__":
    unittest.main()
