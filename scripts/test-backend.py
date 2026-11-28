#!/usr/bin/env python3
"""Run backend tests against a disposable household with synthetic settings."""

import ast
import json
import os
import shutil
import sys
import tempfile
import unittest

from pathlib import Path

from testkit.results import report_dir, run_unittest, verified_suite

ROOT = Path(__file__).resolve().parents[1]


def resolve_names(requested: list[str]) -> list[str]:
    """Expand previous short module names as well as exact, fully qualified selectors."""
    files = sorted(
        path
        for area in ("backend", "contracts", "tooling")
        for path in (ROOT / "tests" / area).rglob("test_*.py")
    )
    modules = {
        ".".join(path.relative_to(ROOT).with_suffix("").parts): path for path in files
    }
    if not requested:
        return list(modules)
    expanded: list[str] = []
    for name in requested:
        if name.startswith("tests."):
            expanded.append(name)
            continue
        stem, _, suffix = name.partition(".")
        matches = [
            module
            for module, path in modules.items()
            if path.stem == stem or path.stem.startswith(stem + "__")
        ]
        if not matches:
            raise ValueError(f"Unknown test module: {stem}")
        if suffix and len(matches) > 1:
            parts = suffix.split(".")
            matches = [
                module
                for module in matches
                for node in ast.parse(modules[module].read_text()).body
                if isinstance(node, ast.ClassDef)
                and node.name == parts[0]
                and (
                    len(parts) == 1
                    or any(
                        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and item.name == parts[1]
                        for item in node.body
                    )
                )
            ]
        if not matches:
            raise ValueError(f"No test matched {name}")
        expanded.extend(module + ("." + suffix if suffix else "") for module in matches)
    return list(dict.fromkeys(expanded))


def main() -> int:
    """Create an isolated synthetic household, load only the shared models and return the unittest result."""
    sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
    dest = (
        Path(os.environ["XUPON_TEST_REPORT"])
        if "XUPON_TEST_REPORT" in os.environ
        else report_dir()
    )
    binary = os.environ.get("XUPON_TEST_BINARY")
    verify_discovery = os.environ.get("XUPON_VERIFY_DISCOVERY") == "1"
    commands_path = dest / "selection.json"
    commands: dict[str, str] = (
        json.loads(commands_path.read_text()) if commands_path.is_file() else {}
    )
    names = resolve_names(sys.argv[1:])
    with tempfile.TemporaryDirectory(prefix="xupon-tests-") as directory:
        root = Path(directory)
        config = root / "config"
        config.mkdir()
        for source in sorted((ROOT / "config").glob("*.json")):
            if source.name.endswith(".example.json"):
                shutil.copyfile(
                    source, config / source.name.replace(".example.json", ".json")
                )
            elif source.name == "pipeline.json" or source.match("waiting-audio*.json"):
                shutil.copyfile(source, config / source.name)
        # Existing acceptance examples exercise a Portuguese household. English defaults
        # and independent language preferences have their own clean-install tests.
        profile = {
            "ui_language": "pt-BR",
            "speech_language": "pt-BR",
            "timezone": "America/Sao_Paulo",
            "holiday_region": "BR",
            "weather_location": "São Paulo, BR",
            "units": "metric",
        }
        (config / "regional.json").write_text(json.dumps(profile), encoding="utf-8")
        voice = json.loads((config / "tts.json").read_text(encoding="utf-8"))
        voice.update(
            voice_id="SyntheticTestVoice",
            language_code="pt",
            api_key_file=str(root / "missing-test-key"),
        )
        (config / "tts.json").write_text(json.dumps(voice), encoding="utf-8")
        os.chdir(root)
        home = root / "home"
        home.mkdir()
        os.environ.update(
            XUPON_ROOT=str(root),
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / ".config"),
            CLOUDSDK_CONFIG=str(home / "gcloud"),
        )
        for key in list(os.environ):
            if (key.startswith("XUPON_") and key != "XUPON_ROOT") or key in (
                "ELEVENLABS_API_KEY",
                "ELEVENLABS_API_KEY_FILE",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "GOOGLE_CLOUD_PROJECT",
                "GCLOUD_PROJECT",
            ):
                os.environ.pop(key)
        if any(name.startswith("tests.e2e.") for name in names):
            os.environ["XUPON_TEST_REPORT"] = str(dest)
            if binary:
                os.environ["XUPON_TEST_BINARY"] = binary
        shutil.copytree(ROOT / "locales", root / "locales")
        models = root / "models"
        models.mkdir()
        # Integration tests need the published models. Keep household classifiers and recordings private.
        for name in (
            "silero_vad.onnx",
            "smart-turn-v3.2-cpu.onnx",
            "melspectrogram.onnx",
            "embedding_model.onnx",
        ):
            source = ROOT / "models" / name
            if source.is_file():
                (models / name).symlink_to(source)
        if verify_discovery:
            suite = verified_suite(names)
        else:
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
        return run_unittest(suite, dest, commands)


if __name__ == "__main__":
    raise SystemExit(main())
