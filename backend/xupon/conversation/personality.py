"""Compose the reply writer's instructions with the selected household personality."""

from pathlib import Path
from typing import TypedDict

from xupon.bootstrap.regional import Language, catalog, message, regional
from xupon.storage.configuration import Profile, profile, read_object
from xupon.voice_interaction.speech_output.reactions import REACTION_INSTRUCTION

DEFAULT_LANGUAGES: dict[str, Language] = {
    "builtin:en": "en",
    "builtin:pt-BR": "pt-BR",
}


class Instructions(TypedDict):
    """Wording for all replies and additional directions for spoken replies."""

    text: str
    voice: str


class Personality(Instructions):
    """A named, editable set of reply instructions."""

    name: str


def default_instructions(language: Language) -> Instructions:
    """Give the worker and dashboard the same built-in wording for the speech catalog."""
    messages = catalog(language)
    return {
        "text": messages["personality.default.text"],
        "voice": messages["personality.default.voice"],
    }


def parse_personality(body: dict[str, object]) -> Personality:
    """Validate a short display name and multiline instructions before persisting them."""
    name, text, voice = body.get("name"), body.get("text"), body.get("voice")
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 80
        or not name.isprintable()
        or not isinstance(text, str)
        or not isinstance(voice, str)
        or any(len(field) > 8000 or "\x00" in field for field in (text, voice))
    ):
        raise ValueError("Invalid personality profile fields")
    return {"name": name.strip(), "text": text, "voice": voice}


def profiles(settings: Profile) -> dict[str, Personality]:
    """Read profiles from the installation, including partial legacy overrides."""
    result: dict[str, Personality] = {}
    saved = settings.get("profiles", {})
    if not isinstance(saved, dict):
        raise ValueError("Invalid personality profiles")
    for key, entry in saved.items():
        if not isinstance(entry, dict) or not isinstance(key, str):
            raise ValueError("Invalid personality profile")
        if key == "xupon":
            entry = {"name": "Xupon", "text": "", "voice": "", **entry}
        result[key] = parse_personality(entry)
    return result


def active_profile_id(settings: Profile, library: dict[str, Personality]) -> str:
    """Fall back to the standard style if a saved selection has no local profile."""
    active = settings.get("active_id", "")
    if not isinstance(active, str):
        raise ValueError("Expected a personality profile ID")
    return active if active in library or active in DEFAULT_LANGUAGES else ""


def reply_instruction(voice_enabled: bool) -> str:
    """Read the worker's pinned selection, keeping literal user text out of formatting templates."""
    prefs = regional()
    base = message("assistant.prompt", spoken=True, language=prefs.speech_language)
    parts = [base]
    settings = profile("personality")
    if settings is None:
        settings = read_object(Path("config/personality.json"), optional=True)
    library = profiles(settings)
    active = active_profile_id(settings, library)
    selected = library.get(active) if active else None
    instructions = selected or default_instructions(
        DEFAULT_LANGUAGES.get(active, prefs.speech_catalog)
    )
    parts.append(instructions["text"])
    if voice_enabled:
        reactions = REACTION_INSTRUCTION.strip()
        if selected is not None:
            parts.extend((instructions["voice"], reactions))
        else:
            parts.extend((reactions, instructions["voice"]))
    return "\n\n".join(part for part in parts if part)
