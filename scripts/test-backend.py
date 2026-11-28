#!/usr/bin/env python3
"""Run backend tests against a disposable household with synthetic settings."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests/backend"


def main() -> int:
    """Create an isolated synthetic household, load only the shared models and return the unittest result."""
    sys.path[:0] = [str(ROOT / "backend"), str(TESTS)]
    with tempfile.TemporaryDirectory(prefix="xupon-tests-") as directory:
        root = Path(directory)
        config = root / "config"
        config.mkdir()
        for source in sorted((ROOT / "config").glob("*.json")):
            if source.name.endswith(".example.json"):
                shutil.copyfile(source, config / source.name.replace(".example.json", ".json"))
            elif source.name == "pipeline.json" or source.match("waiting-audio*.json"):
                shutil.copyfile(source, config / source.name)
        # Existing acceptance examples exercise a Portuguese household. English defaults
        # and independent language preferences have their own clean-install tests.
        profile = {
            "ui_language": "pt-BR", "speech_language": "pt-BR", "timezone": "America/Sao_Paulo",
            "holiday_region": "BR", "weather_location": "São Paulo, BR", "units": "metric",
        }
        (config / "regional.json").write_text(json.dumps(profile), encoding="utf-8")
        voice = json.loads((config / "tts.json").read_text(encoding="utf-8"))
        voice.update(voice_id="SyntheticTestVoice", language_code="pt",
                     api_key_file=str(root / "missing-test-key"))
        (config / "tts.json").write_text(json.dumps(voice), encoding="utf-8")
        os.chdir(root)
        home = root / "home"
        home.mkdir()
        os.environ.update(XUPON_ROOT=str(root), HOME=str(home),
                          XDG_CONFIG_HOME=str(home / ".config"), CLOUDSDK_CONFIG=str(home / "gcloud"))
        for key in list(os.environ):
            if (key.startswith("XUPON_") and key != "XUPON_ROOT") or key in (
                "ELEVENLABS_API_KEY", "ELEVENLABS_API_KEY_FILE", "GOOGLE_APPLICATION_CREDENTIALS",
                "GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT",
            ):
                os.environ.pop(key)
        shutil.copytree(ROOT / "locales", root / "locales")
        models = root / "models"
        models.mkdir()
        # Integration tests need the published models. Keep household classifiers and recordings private.
        for name in ("silero_vad.onnx", "smart-turn-v3.2-cpu.onnx", "melspectrogram.onnx", "embedding_model.onnx"):
            source = ROOT / "models" / name
            if source.is_file():
                (models / name).symlink_to(source)
        loader = unittest.defaultTestLoader
        suite = loader.loadTestsFromNames(sys.argv[1:]) if sys.argv[1:] else loader.discover(str(TESTS))
        return int(not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful())


if __name__ == "__main__":
    raise SystemExit(main())
