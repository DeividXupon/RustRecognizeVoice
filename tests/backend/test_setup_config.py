import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("setup_config", Path(__file__).resolve().parents[2] / "scripts/setup-config.py")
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

    def test_locale_upgrade_keeps_existing_preferences_and_new_installs_start_in_english(self):
        for existing, expected in ((True, "pt-BR"), (False, "en")):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                config = root / "config"
                config.mkdir()
                (config / "regional.example.json").write_text('{"ui_language":"en"}')
                if existing:
                    (config / "tts.json").write_text('{"language_code":"pt"}')
                setup_config.initialize(root)
                profile = config / "regional.json"
                self.assertEqual(json.loads(profile.read_text())["ui_language"], expected)
                profile.write_text('{"ui_language":"en","timezone":"Asia/Tokyo"}')
                setup_config.initialize(root)
                self.assertEqual(json.loads(profile.read_text())["timezone"], "Asia/Tokyo")

    def test_wrapper_preserves_invocation_paths_and_installs_private_profiles_in_selected_root(self):
        import os
        import shutil
        import subprocess

        dist = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            checkout = temp / "source tree"
            caller = temp / "invocation"
            caller.mkdir()
            scripts, templates = checkout / "scripts", checkout / "config"
            scripts.mkdir(parents=True)
            templates.mkdir()
            for name in ("run.sh", "setup-config.py", "project-paths.sh"):
                shutil.copy2(dist / "scripts" / name, scripts / name)
            for name in ("regional.example.json", "cloud.example.json", "pipeline.json"):
                (templates / name).write_text("{}")
            fake_bin = temp / "bin"
            fake_bin.mkdir()
            (fake_bin / "cargo").write_text("#!/bin/sh\nexit 0\n")
            (fake_bin / "cargo").chmod(0o755)
            target = checkout / "custom target/release"
            target.mkdir(parents=True)
            binary = target / "xupon"
            binary.write_text("#!/bin/sh\nprintf '%s\\n' \"$PWD\" \"$XUPON_ROOT\" \"$@\"\n")
            binary.chmod(0o755)
            household = caller / "household"
            household.mkdir()
            (household / ".env").write_text('XUPON_CONFIG_DIR="regional settings"\n')
            env = {"PATH": f"{fake_bin}:{os.environ['PATH']}", "XUPON_ROOT": "household",
                   "CARGO_TARGET_DIR": "custom target"}
            output = subprocess.check_output(["bash", str(scripts / "run.sh"), "--pipeline", "legacy",
                                             "--model", "local/model.onnx"], cwd=caller, env=env, text=True)
            self.assertEqual(output.splitlines()[-6:], [str(caller), str(household), "--pipeline", "legacy",
                                                         "--model", "local/model.onnx"])
            self.assertFalse((templates / "cloud.json").exists())
            self.assertTrue((household / "config/cloud.json").is_file())
            self.assertTrue((household / "config/pipeline.json").is_file())
            self.assertTrue((household / "regional settings/regional.json").is_file())
            self.assertFalse((household / "config/regional.json").exists())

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
