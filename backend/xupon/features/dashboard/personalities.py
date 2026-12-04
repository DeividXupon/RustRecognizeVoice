"""Manage the household's reply personalities independently of speaker enrollment."""

from sqlite3 import Connection
from uuid import uuid4

from xupon.bootstrap.regional import load_settings
from xupon.conversation.personality import (
    DEFAULT_LANGUAGES,
    Personality,
    active_profile_id,
    default_instructions,
    parse_personality,
    profiles,
)
from xupon.features.dashboard.settings import InputError
from xupon.storage import configuration
from xupon.storage.database import Database


def _view(
    active: str, implicit: str, library: dict[str, Personality]
) -> dict[str, object]:
    """Expose both factory profiles and the installation's implicit default."""
    return {
        "active_id": active,
        "default_id": implicit,
        "defaults": [
            {"id": ident, "language": language, **default_instructions(language)}
            for ident, language in DEFAULT_LANGUAGES.items()
        ],
        "profiles": [{"id": key, **entry} for key, entry in library.items()],
    }


def _implicit_default(conn: Connection, database: Database) -> str:
    """Choose the factory profile that matches the installed speech setting."""
    prefs = load_settings(values=configuration.read_profile(conn, database, "regional"))
    return next(
        key
        for key, language in DEFAULT_LANGUAGES.items()
        if language == prefs.speech_catalog
    )


def read(database: Database) -> dict[str, object]:
    """Read the current selection and editor text from the same settings snapshot."""
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        settings = configuration.read_profile(conn, database, "personality")
        library = profiles(settings)
        return _view(
            active_profile_id(settings, library),
            _implicit_default(conn, database),
            library,
        )


def change(database: Database, body: dict[str, object]) -> dict[str, object]:
    """Save or select a profile atomically and request a worker restart only for active changes."""
    action, ident = body.get("action"), body.get("id")
    if not isinstance(ident, str):
        raise InputError("invalid_settings")
    with database.transaction() as conn:
        settings = configuration.read_profile(conn, database, "personality")
        library = profiles(settings)
        active = active_profile_id(settings, library)
        implicit = _implicit_default(conn, database)
        updates: dict[str, object] = {}
        apply = False
        if action == "activate" and body.keys() == {"action", "id"}:
            if ident and ident not in library and ident not in DEFAULT_LANGUAGES:
                raise InputError("personality_missing")
            if ident != settings.get("active_id", ""):
                updates["active_id"] = ident
                apply = (ident or implicit) != (active or implicit)
                active = ident
        elif action == "save" and body.keys() == {
            "action",
            "id",
            "name",
            "text",
            "voice",
        }:
            if ident in DEFAULT_LANGUAGES:
                raise InputError("personality_read_only")
            if ident and ident not in library:
                raise InputError("personality_missing")
            entry = parse_personality(body)
            if any(
                key != ident and other["name"].casefold() == entry["name"].casefold()
                for key, other in library.items()
            ):
                raise InputError("personality_duplicate")
            ident = ident or uuid4().hex
            previous = library.get(ident)
            if previous != entry:
                saved = settings.get("profiles", {})
                assert isinstance(saved, dict)
                updates["profiles"] = {**saved, ident: entry}
                library[ident] = entry
                apply = (
                    active == ident
                    and previous is not None
                    and (
                        previous["text"] != entry["text"]
                        or previous["voice"] != entry["voice"]
                    )
                )
        else:
            raise InputError("invalid_settings")
        fields = configuration.update(conn, database, {"personality": updates})
        revision = configuration.audit(conn, fields, "dashboard") if apply else None
        return {
            **_view(active, implicit, library),
            "id": ident,
            "revision": revision,
        }
