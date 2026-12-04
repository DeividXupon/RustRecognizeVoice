"""Resolve typed configuration profiles and audit SQLite settings changes."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import cast

from xupon.storage import claude_settings, openai_settings
from xupon.storage.fallbacks import FALLBACK_FIELDS
from xupon.storage.database import Database, current

DEFAULT_KILO_MODEL = "kilo-auto/free"
DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
DEFAULT_GEMINI_ROUTER_MODEL = "gemini-3.5-flash-lite"
DEFAULT_KILO_ROUTER_MODEL = "baidu/ernie-5.5-flash-preview:free"
DEFAULT_GROQ_ROUTER_MODEL = "openai/gpt-oss-20b"
DEFAULT_OPENROUTER_ROUTER_MODEL = "baidu/ernie-5.5-flash-preview:free"
DEFAULT_MAX_REPLANS = 3
MAX_REPLANS = 3
KILO_API_KEY_FILE = Path("data/dashboard/kilo/api-key")
ANTHROPIC_API_KEY_FILE = Path("data/dashboard/anthropic/api-key")
OPENAI_API_KEY_FILE = Path("data/dashboard/openai/api-key")
EXA_API_KEY_FILE = Path("data/dashboard/exa/api-key")
GROQ_API_KEY_FILE = Path("data/dashboard/groq/api-key")
OPENROUTER_API_KEY_FILE = Path("data/dashboard/openrouter/api-key")

PROVIDER_DEFAULTS = (
    openai_settings.PROVIDER_DEFAULTS | claude_settings.PROVIDER_DEFAULTS
)
SEARCH_DEFAULTS = openai_settings.SEARCH_DEFAULTS | claude_settings.SEARCH_DEFAULTS
MODEL_DEFAULTS = PROVIDER_DEFAULTS | SEARCH_DEFAULTS

FIELDS = {
    "audio": ("windows_output_device", "windows_output_name"),
    "audio_cues": ("audio_cue_profile", "audio_cue_profiles"),
    "cloud": ("project_id",),
    "personality": ("active_id", "profiles"),
    "pipeline": (
        "followup_seconds",
        "hesitation_seconds",
        "conversation_initial_minutes",
        "conversation_extension_minutes",
        "max_replans",
        "audio_queue_chunks",
    ),
    "providers": (
        *FALLBACK_FIELDS,
        *PROVIDER_DEFAULTS,
        "stt",
        "speaker_identification",
        "llm",
        "gemini_model",
        "kilo_model",
        "router",
        "router_model",
        "kilo_router_model",
        "groq_router_model",
        "openrouter_router_model",
        "tts",
    ),
    "regional": (
        "ui_language",
        "speech_language",
        "timezone",
        "holiday_region",
        "weather_location",
        "units",
    ),
    "research": (
        "enabled",
        "engines",
        "searxng_url",
        "exa_model",
        *SEARCH_DEFAULTS,
    ),
    "speakers": ("enabled", "model"),
    "wake": ("wake_model_id", "models", "wake_thresholds"),
    "tts": (
        "provider",
        "voice_id",
        "piper_voice",
        "model",
        "language_code",
        "api_key_file",
        "stability",
        "style_id",
        "base_direction",
    ),
}
Profile = dict[str, object]
Profiles = dict[str, Profile]
_pinned: Profiles | None = None


def provider_key_paths() -> dict[str, Path]:
    """Locate the private credentials edited by the Services form."""
    return {
        "kilo_api_key": KILO_API_KEY_FILE,
        "groq_api_key": GROQ_API_KEY_FILE,
        "anthropic_api_key": ANTHROPIC_API_KEY_FILE,
        "openai_api_key": OPENAI_API_KEY_FILE,
        "exa_api_key": EXA_API_KEY_FILE,
        "openrouter_api_key": OPENROUTER_API_KEY_FILE,
    }


def read_object(path: Path, *, optional: bool = False) -> Profile:
    """Read one legacy profile and reject malformed objects before recording an import."""
    try:
        value: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if optional:
            return {}
        raise
    if not isinstance(value, dict):
        raise ValueError(f"Expected an object in {path.name}")
    return cast(Profile, value)


def scope(database: Database, section: str) -> str:
    """Key regional and provider values by their selected legacy preference directory."""
    if section not in ("regional", "providers"):
        return ""
    directory = Path(os.getenv("XUPON_CONFIG_DIR") or "config").expanduser()
    return str((database.root / directory).resolve())


def legacy_path(database: Database, section: str) -> Path:
    """Return the original path for an installation setting section."""
    directory = scope(database, section) or database.root / "config"
    return Path(directory) / f"{section}.json"


def ensure_section(conn: sqlite3.Connection, database: Database, section: str) -> None:
    """Import each selected profile directory once and record even an absent local file."""
    location = scope(database, section)
    key = f"settings:{location}:{section}"
    if conn.execute("SELECT 1 FROM imports WHERE name=?", (key,)).fetchone():
        return
    path = legacy_path(database, section)
    values = read_object(path, optional=True)
    if section == "regional" and not path.exists():
        old_voice = read_object(path.with_name("tts.json"), optional=True)
        if old_voice.get("language_code") in ("pt", "pt-BR"):
            values = {
                "ui_language": "pt-BR",
                "speech_language": "pt-BR",
                "timezone": "America/Sao_Paulo",
                "weather_location": "São Paulo, BR",
                "holiday_region": "BR",
                "units": "metric",
            }
    conn.executemany(
        "INSERT INTO settings(scope,section,key,value) VALUES(?,?,?,?)",
        (
            (location, section, field, json.dumps(values[field], allow_nan=False))
            for field in FIELDS[section]
            if field in values
        ),
    )
    conn.execute("INSERT INTO imports VALUES(?,?)", (key, time.time()))


def read_profile(conn: sqlite3.Connection, database: Database, section: str) -> Profile:
    """Overlay local values on the shipped defaults within the caller's read transaction."""
    filename = "pipeline.json" if section == "pipeline" else f"{section}.example.json"
    values = read_object(database.root / "config" / filename, optional=True)
    values = {key: values[key] for key in FIELDS[section] if key in values}
    values.update(
        (row["key"], json.loads(row["value"]))
        for row in conn.execute(
            "SELECT key,value FROM settings WHERE scope=? AND section=?",
            (scope(database, section), section),
        )
    )
    if section == "speakers":
        values["speaker_ids"] = [
            row[0]
            for row in conn.execute(
                "SELECT speaker_id FROM speaker_identities WHERE provider='elevenlabs' AND enabled=1 ORDER BY speaker_id"
            )
        ]
    return values


def profile(section: str) -> Profile | None:
    """Return the active database profile, or allow direct legacy callers to read their file."""
    if _pinned is not None:
        return _pinned[section].copy()
    database = current()
    if database is None:
        return None
    with database.connect(readonly=True) as conn:
        return read_profile(conn, database, section)


def validate_replan_limit(value: object) -> int:
    """Accept an integer number of semantic replans within the request budget."""
    if type(value) is not int or not 0 <= value <= MAX_REPLANS:
        raise ValueError("max_replans must be an integer between 0 and 3")
    return value


def request_replan_limit() -> int:
    """Read the pinned request budget, using the public pipeline defaults for direct callers."""
    values = profile("pipeline")
    if values is None:
        values = read_object(Path("config/pipeline.json"), optional=True)
    return validate_replan_limit(values.get("max_replans", DEFAULT_MAX_REPLANS))


def pin(database: Database) -> int | None:
    """Load one coherent snapshot for a new voice process and return its revision."""
    global _pinned
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        _pinned = {name: read_profile(conn, database, name) for name in FIELDS}
        return latest_revision(conn)


def unpin() -> None:
    """Release the process configuration snapshot on worker shutdown."""
    global _pinned
    _pinned = None


def latest_revision(conn: sqlite3.Connection) -> int | None:
    """Return the newest saved preferences revision when one exists."""
    return cast(
        int | None, conn.execute("SELECT max(id) FROM settings_revisions").fetchone()[0]
    )


def audit(conn: sqlite3.Connection, fields: list[tuple[str, str]], origin: str) -> int:
    """Record a durable batch with field names and supersede older unscheduled batches."""
    now = time.time()
    conn.execute(
        "UPDATE settings_revisions SET state='superseded', completed_at=? WHERE state='pending'",
        (now,),
    )
    ident = conn.execute(
        "INSERT INTO settings_revisions(saved_at,origin,state) VALUES(?,?,'pending')",
        (now, origin),
    ).lastrowid
    assert ident is not None
    conn.executemany(
        "INSERT INTO settings_changes VALUES (?,?,?)",
        ((ident, *field) for field in fields),
    )
    return ident


def update(
    conn: sqlite3.Connection, database: Database, changes: dict[str, Profile]
) -> list[tuple[str, str]]:
    """Upsert just the validated fields and return the audit keys."""
    fields: list[tuple[str, str]] = []
    for section, values in changes.items():
        rows = []
        for key, value in values.items():
            if key not in FIELDS[section]:
                raise ValueError("Unsupported setting")
            fields.append((section, key))
            rows.append(
                (
                    scope(database, section),
                    section,
                    key,
                    json.dumps(value, allow_nan=False),
                )
            )
        conn.executemany(
            """INSERT INTO settings VALUES (?,?,?,?)
            ON CONFLICT(scope,section,key) DO UPDATE SET value=excluded.value""",
            rows,
        )
    return fields


def revision_status(database: Database) -> list[dict[str, object]]:
    """Return the recent application history and field names for the settings page."""
    with database.connect(readonly=True) as conn:
        return [
            {
                **dict(row),
                "fields": [
                    field[0]
                    for field in conn.execute(
                        "SELECT key FROM settings_changes WHERE revision_id=? ORDER BY section,key",
                        (row["id"],),
                    )
                ],
            }
            for row in conn.execute(
                "SELECT id,saved_at,origin,state,completed_at FROM settings_revisions ORDER BY id DESC LIMIT 15"
            )
        ]
