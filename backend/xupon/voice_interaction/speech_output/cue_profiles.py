"""Resolve bundled and local audio-cue profiles, including legacy installations."""

import json
from copy import deepcopy
from pathlib import Path
from typing import TypedDict, cast

from xupon.bootstrap.regional import catalog, message, regional
from xupon.voice_interaction.speech_output.error_audio import clip_directory
from xupon.voice_interaction.speech_output.waiting_audio import (
    WaitingSettings,
    empty_settings,
    legacy_settings_path,
    load_settings,
)

BUNDLED = "default"
BUNDLED_DIRECTORY = "xupon/assets/audio-cues"
BUNDLED_ASSETS = Path(__file__).resolve().parents[3] / BUNDLED_DIRECTORY
PERSONAL = "personal"
ERROR_ID = "_service-error"
GROUPS = (
    "waiting",
    "listening",
    "research",
    "research_loop",
    "research_found",
    "farewell_answered",
    "farewell_incomplete",
    "error",
)


class CueProfile(TypedDict):
    """A named library with separate speech-language catalogs."""

    name: str
    catalogs: dict[str, WaitingSettings]


def _legacy_error(locale: str) -> str | None:
    """Obtain an existing announcement's private script from its local manifest."""
    path = clip_directory(locale) / "service-error.json"
    try:
        if path.stat().st_size > 16_384:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    text = data.get("text") if isinstance(data, dict) else None
    return text if isinstance(text, str) and 1 <= len(text.strip()) <= 600 else None


def profiles(values: dict[str, object]) -> dict[str, CueProfile]:
    """Add the bundled catalog while keeping saved and legacy local profiles first."""
    saved = values.get("audio_cue_profiles")
    entries = (
        cast(dict[str, CueProfile], saved)
        if isinstance(saved, dict)
        else _legacy_profiles()
    )
    return {
        **entries,
        BUNDLED: {
            "name": message("audio.default_profile"),
            "catalogs": {
                "pt": load_settings(BUNDLED_ASSETS / "pt-BR.json"),
                "en": load_settings(BUNDLED_ASSETS / "en.json"),
            },
        },
    }


def _legacy_profiles() -> dict[str, CueProfile]:
    """Expose a previously installed catalog and error announcement as a personal profile."""
    catalogs = {}
    for code, locale in (("pt", "pt-BR"), ("en", "en")):
        path = legacy_settings_path(code)
        script = _legacy_error(locale)
        if path.is_file() or script:
            settings = load_settings(path) if path.is_file() else empty_settings(code)
            strings = catalog(locale)
            if script:
                settings["presets"].append(
                    {
                        "id": ERROR_ID,
                        "label": strings["audio.error_label"],
                        "script": script,
                        "purpose": "error",
                    }
                )
            catalogs[code] = settings
    return (
        {PERSONAL: {"name": message("audio.personal_profile"), "catalogs": catalogs}}
        if catalogs
        else {}
    )


def active_id(values: dict[str, object], entries: dict[str, CueProfile]) -> str:
    """Use the saved active profile or the first available profile after deletion."""
    ident = values.get("audio_cue_profile")
    return (
        ident
        if isinstance(ident, str) and ident in entries
        else next(iter(entries), "")
    )


def settings_for(profile: CueProfile | None) -> WaitingSettings:
    """Return an editable copy for the current speech language."""
    code = "pt" if regional().speech_code == "pt" else "en"
    if profile is not None and code in profile["catalogs"]:
        return deepcopy(profile["catalogs"][code])
    return empty_settings(code)


def speech_catalog_code() -> str:
    """Choose the persisted catalog slot for the effective speech language."""
    return "pt" if regional().speech_code == "pt" else "en"
