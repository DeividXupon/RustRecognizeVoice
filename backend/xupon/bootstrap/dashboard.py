"""Handle private JSON-lines administration requests from the Rust HTTP server."""

import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote

from xupon.adapters.auth.elevenlabs.credentials import load_api_key, validate_api_key
from xupon.adapters.auth.google.login import GoogleLogin
from xupon.adapters.auth.google.paths import credentials_configured
from xupon.features.calendar.events import CalendarError
from xupon.features.dashboard.activity import activity, overview, turn_details
from xupon.features.dashboard.household import agenda, conversation, people, sessions
from xupon.features.dashboard.settings import InputError, save, settings
from xupon.storage.configuration import audit
from xupon.storage.database import Database, activate
from xupon.storage.migration import initialize


def query(body: dict[str, object]) -> dict[str, str]:
    """Decode at most a few query parameters forwarded from the Rust listener."""
    value = body.get("query", "")
    if not isinstance(value, str) or len(value) > 2048:
        raise InputError("invalid_filter")
    return dict(parse_qsl(value, max_num_fields=12))


def dispatch(
    database: Database, login: GoogleLogin, route: str, body: dict[str, object]
) -> dict[str, object]:
    """Run an allowlisted read or configuration operation."""
    if route == "read":
        return settings(load_api_key, credentials_configured())
    if route == "save":
        return {"revision": save(body, validate_api_key)}
    if route == "start":
        return dict(login.start())
    if route == "cancel":
        login.cancel(body)
        return {}
    if route == "finish":
        login.finish(body)
        with database.transaction() as conn:
            return {"revision": audit(conn, [("credentials", "google")], "dashboard")}
    if route == "overview":
        return overview(database)
    if route == "activity":
        return activity(database, query(body))
    if route == "conversation":
        return conversation(database, query(body))
    if route == "sessions":
        return sessions(database, query(body))
    if route == "agenda":
        return agenda(database, query(body))
    if route == "people":
        return people(database, query(body))
    if route == "turn":
        ident = body.get("id")
        if not isinstance(ident, str):
            raise InputError("invalid_filter")
        return turn_details(database, unquote(ident)) or {"error": "turn_not_found"}
    raise InputError("invalid_settings")


def main() -> None:
    """Serve typed reads and serialized edits without exposing raw storage exceptions."""
    login = GoogleLogin()
    database = Database(Path.cwd())
    initialized = False
    try:
        for line in sys.stdin:
            try:
                route, body = json.loads(line)
                if not isinstance(body, dict):
                    raise InputError("invalid_settings")
                if not initialized:
                    initialize(database)
                    activate(database)
                    initialized = True
                result = dispatch(database, login, route, body)
            except InputError as error:
                result = {"error": str(error)}
            except CalendarError:
                result = {"error": "invalid_filter"}
            except (ValueError, TypeError, KeyError):
                result = {
                    "error": "invalid_settings"
                    if initialized
                    else "storage_unavailable"
                }
            except (sqlite3.Error, OSError, RuntimeError):
                result = {"error": "storage_unavailable"}
            print(json.dumps(result, allow_nan=False), flush=True)
    finally:
        login.close()


if __name__ == "__main__":
    main()
