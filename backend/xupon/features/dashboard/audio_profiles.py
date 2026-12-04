"""Apply profile and audio-cue edits as installation-local settings revisions."""

from uuid import uuid4

from xupon.features.dashboard.settings import InputError
from xupon.storage import configuration
from xupon.storage.database import Database
from xupon.voice_interaction.speech_output.cue_audio import spoken_text
from xupon.voice_interaction.speech_output.cue_profiles import (
    BUNDLED,
    GROUPS,
    CueProfile,
    active_id,
    profiles,
    settings_for,
    speech_catalog_code,
)
from xupon.voice_interaction.speech_output.waiting_audio import Preset


def _edit_cue(entry: CueProfile, action: object, body: dict[str, object]) -> None:
    """Create, update or remove a cue in the current speech locale."""
    settings = settings_for(entry)
    ident = body.get("id", "")
    if not isinstance(ident, str):
        raise InputError("audio_cue_missing")
    existing = next(
        (preset for preset in settings["presets"] if preset["id"] == ident), None
    )
    loop = settings.get("research_loop")
    edits_loop = bool(loop and loop["id"] == ident)
    if ident and existing is None and not edits_loop:
        raise InputError("audio_cue_missing")
    if action == "delete_cue" and not ident:
        raise InputError("audio_cue_missing")
    if action == "save_cue":
        script, group = body.get("script"), body.get("group")
        if (
            not isinstance(script, str)
            or not 1 <= len(script.strip()) <= 600
            or any(not char.isprintable() and char not in "\r\n\t" for char in script)
            or not (label := spoken_text(script))
            or not isinstance(group, str)
            or group not in GROUPS
        ):
            raise InputError("audio_cue_invalid_text")
        preset: Preset = {
            "id": ident or uuid4().hex,
            "label": label,
            "script": script.strip(),
            "purpose": group,
        }
        if group.startswith("farewell_"):
            preset["purpose"], preset["outcome"] = group.split("_", 1)
            if existing and "weight" in existing:
                preset["weight"] = existing["weight"]
        if existing is not None:
            settings["presets"][settings["presets"].index(existing)] = preset
        else:
            settings["presets"].append(preset)
    elif existing is not None:
        settings["presets"].remove(existing)
    if edits_loop:
        settings.pop("research_loop", None)
    entry["catalogs"][speech_catalog_code()] = settings


def change(database: Database, body: dict[str, object]) -> int | None:
    """Persist a catalog edit atomically and schedule active changes after the voice turn."""
    action, selected = body.get("action"), body.get("profile")
    with database.transaction() as conn:
        values = configuration.read_profile(conn, database, "audio_cues")
        entries = profiles(values)
        active = active_id(values, entries)
        apply = True
        if action in ("create_profile", "copy_profile"):
            if action == "copy_profile" and selected != BUNDLED:
                raise InputError("audio_cue_profile_missing")
            name = body.get("name")
            if (
                not isinstance(name, str)
                or not 1 <= len(name.strip()) <= 80
                or not name.strip().isprintable()
            ):
                raise InputError("audio_cue_invalid_profile")
            if any(
                entry["name"].casefold() == name.strip().casefold()
                for entry in entries.values()
            ):
                raise InputError("audio_cue_duplicate_profile")
            active = uuid4().hex
            entries[active] = {
                "name": name.strip(),
                "catalogs": entries[BUNDLED]["catalogs"]
                if action == "copy_profile"
                else {},
            }
        elif not isinstance(selected, str) or selected not in entries:
            raise InputError("audio_cue_profile_missing")
        elif action == "select_profile":
            if active == selected:
                return None
            active = selected
        elif selected == BUNDLED:
            raise InputError("audio_cue_profile_read_only")
        elif action == "delete_profile":
            del entries[selected]
            apply = active == selected
            if apply:
                active = next(iter(entries), "")
        elif action in ("save_cue", "delete_cue"):
            _edit_cue(entries[selected], action, body)
            apply = active == selected
        else:
            raise InputError("invalid_settings")
        del entries[BUNDLED]
        fields = configuration.update(
            conn,
            database,
            {
                "audio_cues": {
                    "audio_cue_profile": active,
                    "audio_cue_profiles": entries,
                }
            },
        )
        return configuration.audit(conn, fields, "dashboard") if apply else None
