#!/usr/bin/env python3
"""Create missing household settings from the distribution's public templates."""

import json
import os
from pathlib import Path


def preference_directory(root: Path) -> Path:
    """Resolve the installation-specific location used to initialize household preferences."""
    value = os.environ.get("XUPON_CONFIG_DIR")
    dotenv = root / ".env"
    if not value and dotenv.is_file():
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            key, separator, raw = line.strip().partition("=")
            if separator and key.strip() == "XUPON_CONFIG_DIR":
                raw = raw.strip()
                if raw.startswith(("'", '"')) and raw.endswith(raw[0]):
                    raw = raw[1:-1]
                value = raw
    return root / Path(value or "config").expanduser()


def initialize(
    root: Path, checkout: Path | None = None, preferences: Path | None = None
) -> list[Path]:
    """Install absent public templates and preserve the household's existing local configuration."""
    templates = (checkout or root) / "config"
    household = root / "config"
    preferences = preferences or household
    voice_path = household / "tts.json"
    try:
        language = json.loads(voice_path.read_text(encoding="utf-8")).get(
            "language_code"
        )
    except (OSError, ValueError, AttributeError):
        language = None
    sources = sorted(templates.glob("*.example.json"))
    # The pipeline reads its checked-in defaults directly.
    if (
        household.resolve() != templates.resolve()
        and (templates / "pipeline.json").is_file()
    ):
        sources.append(templates / "pipeline.json")
    created = []
    for source in sources:
        name = source.name.replace(".example.json", ".json")
        directory = (
            preferences if name in ("regional.json", "providers.json") else household
        )
        target = directory / name
        if target.exists():
            continue
        content = source.read_text(encoding="utf-8")
        json.loads(content)
        if name == "regional.json" and language in ("pt", "pt-BR"):
            legacy_profile = {
                "ui_language": "pt-BR",
                "speech_language": "pt-BR",
                "timezone": "America/Sao_Paulo",
                "holiday_region": "BR",
                "weather_location": "São Paulo, BR",
                "units": "metric",
            }
            content = json.dumps(legacy_profile, ensure_ascii=False, indent=2) + "\n"
        directory.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(content)
        created.append(target)
    return created


if __name__ == "__main__":
    checkout = Path(__file__).resolve().parents[1]
    root = Path(os.environ.get("XUPON_ROOT") or checkout).resolve()
    for path in initialize(root, checkout, preference_directory(root)):
        print(f"Created {path}.")
