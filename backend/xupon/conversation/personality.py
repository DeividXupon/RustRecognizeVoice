"""Compose the reply writer's instructions with the selected household personality."""

from pathlib import Path
from typing import TypedDict

from xupon.bootstrap.regional import RegionalSettings, catalog, message, regional
from xupon.storage.configuration import Profile, profile, read_object
from xupon.voice_interaction.speech_output.reactions import REACTION_INSTRUCTION


class Personality(TypedDict):
    """Editable wording for all replies and optional additional directions for spoken replies."""

    name: str
    text: str
    voice: str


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


def profiles(settings: Profile, prefs: RegionalSettings) -> dict[str, Personality]:
    """Resolve saved profiles and the bundled Xupon text in the household speech language."""
    messages = catalog(prefs.speech_catalog)
    result: dict[str, Personality] = {
        "xupon": {
            "name": "Xupon",
            "text": messages["personality.xupon.text"].format(
                language=prefs.speech_language
            ),
            "voice": messages["personality.xupon.voice"].strip(),
        }
    }
    saved = settings.get("profiles", {})
    if not isinstance(saved, dict):
        raise ValueError("Invalid personality profiles")
    for key, entry in saved.items():
        if not isinstance(entry, dict) or not isinstance(key, str):
            raise ValueError("Invalid personality profile")
        if key == "xupon":
            entry = {**result["xupon"], **entry}
        result[key] = parse_personality(entry)
    return result


def reply_instruction(voice_enabled: bool) -> str:
    """Read the worker's pinned selection, keeping literal user text out of formatting templates."""
    prefs = regional()
    base = message("assistant.prompt", spoken=True, language=prefs.speech_language)
    parts = [base]
    settings = profile("personality")
    if settings is None:
        settings = read_object(Path("config/personality.json"), optional=True)
    active = settings.get("active_id", "")
    if not isinstance(active, str):
        raise ValueError("Expected a personality profile ID")
    if active:
        selected = profiles(settings, prefs).get(active)
        if selected is None:
            raise ValueError("Unknown active personality profile")
        parts.append(selected["text"])
        if voice_enabled:
            parts.append(selected["voice"])
    if voice_enabled:
        parts.append(REACTION_INSTRUCTION.strip())
    return "\n\n".join(part for part in parts if part)
