"""Manage the household's reply personalities independently of speaker enrollment."""

from uuid import uuid4

from xupon.bootstrap.regional import load_settings
from xupon.conversation.personality import Personality, parse_personality, profiles
from xupon.features.dashboard.settings import InputError
from xupon.storage import configuration
from xupon.storage.database import Database


def _view(active: object, library: dict[str, Personality]) -> dict[str, object]:
    """Expose the saved selection and profiles in the dashboard's editing format."""
    return {
        "active_id": active,
        "profiles": [{"id": key, **entry} for key, entry in library.items()],
    }


def read(database: Database) -> dict[str, object]:
    """Read the current selection and editor text from the same settings snapshot."""
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        settings = configuration.read_profile(conn, database, "personality")
        prefs = load_settings(
            values=configuration.read_profile(conn, database, "regional")
        )
        return _view(settings.get("active_id", ""), profiles(settings, prefs))


def change(database: Database, body: dict[str, object]) -> dict[str, object]:
    """Save or select a profile atomically and request a worker restart only for active changes."""
    action, ident = body.get("action"), body.get("id")
    if not isinstance(ident, str):
        raise InputError("invalid_settings")
    with database.transaction() as conn:
        settings = configuration.read_profile(conn, database, "personality")
        prefs = load_settings(
            values=configuration.read_profile(conn, database, "regional")
        )
        library = profiles(settings, prefs)
        active = settings.get("active_id", "")
        if ident and ident not in library:
            raise InputError("personality_missing")
        updates: dict[str, object] = {}
        apply = False
        if action == "activate" and body.keys() == {"action", "id"}:
            if ident != active:
                active = ident
                updates["active_id"] = ident
                apply = True
        elif action == "save" and body.keys() == {
            "action",
            "id",
            "name",
            "text",
            "voice",
        }:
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
                record = dict(entry)
                if ident == "xupon":
                    # Keep untouched bundled directions in the configured speech language.
                    defaults = profiles({}, prefs)["xupon"]
                    record = {
                        key: value
                        for key, value in record.items()
                        if value != defaults.get(key)
                    }
                updates["profiles"] = {**saved, ident: record}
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
        return {**_view(active, library), "id": ident, "revision": revision}
