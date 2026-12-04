"""Handle private JSON-lines administration requests from the Rust HTTP server."""

import json
import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import parse_qsl, unquote

import httpx

from xupon.adapters.auth.elevenlabs.credentials import load_api_key, validate_api_key
from xupon.adapters.auth.google.login import GoogleLogin
from xupon.adapters.auth.google.paths import credentials_configured
from xupon.adapters.auth.google.projects import projects
from xupon.adapters.intent_routing._chat_completions.catalog import valid_id
from xupon.adapters.intent_routing.groq import catalog as groq_catalog
from xupon.adapters.intent_routing.openrouter import catalog as openrouter_catalog
from xupon.adapters.llm.claude import catalog as claude_catalog
from xupon.adapters.llm.gemini import catalog as gemini_catalog
from xupon.adapters.llm.kilo import catalog as kilo_catalog
from xupon.adapters.llm.openai import catalog as openai_catalog
from xupon.adapters.wake_word.openwakeword.metrics import inspect_model
from xupon.adapters.wake_word.openwakeword.validate import verify as verify_wake_model
from xupon.features.calendar.events import CalendarError
from xupon.features.dashboard import personalities, wake_models
from xupon.features.dashboard.activity import (
    activity,
    overview,
    turn_details,
    turn_request_payload,
)
from xupon.features.dashboard.household import agenda, conversation, people, sessions
from xupon.features.dashboard.settings import InputError, save, settings
from xupon.storage.configuration import audit
from xupon.storage.database import Database, activate
from xupon.storage.migration import initialize
from xupon.storage.piper_settings import PIPER_VOICES
from xupon.storage.provider_details import (
    ProviderDetails,
    ProviderFailure,
    record_failure,
)
from xupon.storage.telemetry import insert_log


def query(body: dict[str, object]) -> dict[str, str]:
    """Decode at most a few query parameters forwarded from the Rust listener."""
    value = body.get("query", "")
    if not isinstance(value, str) or len(value) > 2048:
        raise InputError("invalid_filter")
    return dict(parse_qsl(value, max_num_fields=12))


def model_catalog(filters: dict[str, str]) -> dict[str, object]:
    """Serve model suggestions for the selected role and verify OpenRouter choices."""
    provider, model = filters.get("provider"), filters.get("model")
    capability = filters.get("capability", "intent")
    providers = {
        "claude": claude_catalog.models,
        "gemini": gemini_catalog.models,
        "openai": openai_catalog.models,
        "groq": groq_catalog.models,
        "openrouter": openrouter_catalog.models,
    }
    if (
        capability not in ("intent", "writer")
        or provider not in (*providers, "kilo")
        or (
            capability == "writer"
            and provider not in ("gemini", "kilo", "openai", "claude")
        )
        or (model is not None and (provider != "openrouter" or not valid_id(model)))
    ):
        raise InputError("invalid_filter")
    try:
        if model is not None:
            return {"compatible": openrouter_catalog.compatible(model)}
        if provider == "kilo":
            return {"models": kilo_catalog.models(intent=capability == "intent")}
        assert provider is not None
        return {"models": providers[provider]()}
    except (httpx.HTTPError, ValueError):
        raise InputError("model_catalog_unavailable") from None


def google_failure(
    database: Database, code: str, operation: str, error: Exception
) -> None:
    """Keep sanitized Google CLI failure details in local Activity."""
    details: ProviderDetails = {"operation": operation}
    record_failure(details, error)
    with database.transaction() as conn:
        insert_log(conn, None, None, "dashboard", "error", code, json.dumps(details))


def dispatch(
    database: Database, login: GoogleLogin, route: str, body: dict[str, object]
) -> dict[str, object]:
    """Run an allowlisted read or configuration operation."""
    if route == "read":
        return {
            **settings(load_api_key, credentials_configured()),
            "piper_voices": list(PIPER_VOICES.items()),
        }
    if route == "personalities":
        return personalities.read(database)
    if route in ("audio_cues", "change_audio_cues", "play_audio_cue"):
        from xupon.bootstrap.dashboard_audio import handle

        return handle(database, route, body)
    if route == "change_personality":
        return personalities.change(database, body)
    if route == "wake_models":
        return {
            **wake_models.read(database, inspect_model),
            "locked": os.getenv("XUPON_DASHBOARD_WAKE_LOCKED") == "1",
        }
    if route == "select_wake_model":
        if os.getenv("XUPON_DASHBOARD_WAKE_LOCKED") == "1":
            raise InputError("wake_model_locked")
        if "threshold" in body:
            return wake_models.edit_threshold(database, body, inspect_model)
        return wake_models.select(database, body, inspect_model)
    if route == "upload_wake_model":
        fields = query(body)
        source = body.get("staged_file")
        if not isinstance(source, str):
            raise InputError("wake_invalid_model")
        return wake_models.upload(
            database,
            Path(source),
            fields.get("name", ""),
            fields.get("filename", ""),
            verify_wake_model,
            inspect_model,
        )
    if route == "models":
        return model_catalog(query(body))
    if route == "save":
        return {"revision": save(body, validate_api_key)}
    if route == "start":
        return dict(login.start())
    if route == "google_projects":
        try:
            return {"projects": projects(login.sdk)}
        except (OSError, ProviderFailure) as error:
            google_failure(
                database, "google_projects_unavailable", "google_projects_list", error
            )
            raise InputError("google_projects_unavailable") from None
    if route == "google_install":

        def install_failed(error: Exception) -> None:
            """Keep the upstream response in Activity and return a stable browser error."""
            google_failure(
                database, "google_install_failed", "google_cloud_cli_download", error
            )

        return {"status": login.sdk.start(body.get("consent"), install_failed)}
    if route == "google_install_status":
        return {"status": login.sdk.status()}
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
    if route == "request_payload":
        event_id = body.get("event_id")
        if type(event_id) is not int:
            raise InputError("invalid_filter")
        return turn_request_payload(database, query(body).get("turn_id", ""), event_id)
    raise InputError("invalid_settings")


def main() -> None:
    """Serve typed reads and serialized edits without exposing raw storage exceptions."""
    database = Database(Path.cwd())
    login = GoogleLogin(database.root)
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
