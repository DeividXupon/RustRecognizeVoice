"""Read public installation settings and atomically replace edited profile files."""

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from xupon.bootstrap.regional import load_settings
from xupon.conversation.memory import DEFAULT_CONTEXT_MINUTES
from xupon.features.research.settings import (
    DEFAULT_EXA_MODEL,
    ENGINE_LABELS,
    EXA_MODELS,
    external_searxng_url,
)
from xupon.storage import configuration as db_settings
from xupon.storage.fallbacks import FALLBACK_FIELDS, PROVIDER_OPTIONS, parse_fallbacks
from xupon.storage.database import current
from xupon.voice_interaction.speech_output.ports import VoiceError

REGIONAL = (
    "ui_language",
    "speech_language",
    "timezone",
    "weather_location",
    "units",
    "holiday_region",
)
PROFILES = {
    **dict.fromkeys(db_settings.PROVIDER_DEFAULTS, "providers"),
    **dict.fromkeys(db_settings.SEARCH_DEFAULTS, "research"),
    **dict.fromkeys(FALLBACK_FIELDS, "providers"),
    **dict.fromkeys(REGIONAL, "regional"),
    "stt": "providers",
    "llm": "providers",
    "gemini_model": "providers",
    "kilo_model": "providers",
    "voice_id": "tts",
    "project_id": "cloud",
    "tts_provider": "providers",
    "tts_model": "tts",
    "router": "providers",
    "router_model": "providers",
    "kilo_router_model": "providers",
    "groq_router_model": "providers",
    "openrouter_router_model": "providers",
    "speaker_identification": "providers",
    "research_enabled": "research",
    "search_engines": "research",
    "exa_model": "research",
    "searxng_url": "research",
    "windows_output_device": "audio",
    "conversation_initial_minutes": "pipeline",
    "conversation_extension_minutes": "pipeline",
    "max_replans": "pipeline",
}
ENV = {
    **{k: f"XUPON_{k.upper()}" for k in db_settings.PROVIDER_DEFAULTS},
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    **{k: f"XUPON_{k.upper()}" for k in REGIONAL},
    "stt": "XUPON_STT_PROVIDER",
    "llm": "XUPON_LLM_PROVIDER",
    "gemini_model": "XUPON_GEMINI_MODEL",
    "kilo_model": "XUPON_KILO_MODEL",
    "kilo_api_key": "KILO_API_KEY",
    "voice_id": "XUPON_TTS_VOICE_ID",
    "tts_provider": "XUPON_TTS_PROVIDER",
    "project_id": "GOOGLE_CLOUD_PROJECT",
    "api_key": "ELEVENLABS_API_KEY",
    "router": "XUPON_ROUTER_PROVIDER",
    "router_model": "XUPON_ROUTER_MODEL",
    "kilo_router_model": "XUPON_KILO_ROUTER_MODEL",
    "groq_router_model": "XUPON_GROQ_ROUTER_MODEL",
    "openrouter_router_model": "XUPON_OPENROUTER_ROUTER_MODEL",
    "groq_api_key": "GROQ_API_KEY",
    "exa_api_key": "EXA_API_KEY",
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "speaker_identification": "XUPON_SPEAKER_IDENTIFICATION_PROVIDER",
}
STORE_KEY = {
    "tts_provider": "tts",
    "tts_model": "model",
    "research_enabled": "enabled",
    "search_engines": "engines",
}


class InputError(ValueError):
    """A stable error code safe to return in a browser response."""


def profile_path(name: str) -> Path:
    """Respect the separate configuration directory used by regional and provider loaders."""
    folder = (
        os.environ.get("XUPON_CONFIG_DIR", "config")
        if name in ("regional", "providers")
        else "config"
    )
    return Path(folder) / f"{name}.json"


def profile(name: str) -> dict[str, object]:
    """Use the installation template when a household has not saved a profile yet."""
    stored = db_settings.profile(name)
    if stored is not None:
        return stored
    path = profile_path(name)
    source = path if path.exists() else Path("config") / f"{name}.example.json"
    value: object = json.loads(source.read_bytes())
    if not isinstance(value, dict):
        raise InputError("invalid_settings")
    return cast(dict[str, object], value)


def locked_fields() -> list[str]:
    """Identify settings controlled by external process or launcher overrides."""
    fields = [k for k, name in ENV.items() if os.environ.get(name)]
    if os.environ.get("XUPON_DASHBOARD_PROJECT"):
        fields.append("project_id")
    return fields


def settings(
    load_api_key: Callable[[Mapping[str, object]], str], google_configured: bool
) -> dict[str, object]:
    """Return displayable settings and override flags, omitting key and credential contents."""
    profiles = {n: profile(n) for n in set(PROFILES.values())}
    values: dict[str, object] = {
        key: os.environ.get(ENV.get(key, ""))
        or profiles[section].get(STORE_KEY.get(key, key), "")
        for key, section in PROFILES.items()
    }
    for key in FALLBACK_FIELDS:
        chain = profiles["providers"].get(key, [])
        values[key] = ",".join(parse_fallbacks(FALLBACK_FIELDS[key], chain))
    values["llm"] = values["llm"] or "gemini"
    tts_provider = values["tts_provider"]
    values["tts_provider"] = (
        tts_provider.strip() if isinstance(tts_provider, str) else ""
    ) or "elevenlabs"
    values["gemini_model"] = values["gemini_model"] or db_settings.DEFAULT_GEMINI_MODEL
    values["kilo_model"] = values["kilo_model"] or db_settings.DEFAULT_KILO_MODEL
    values["router"] = values["router"] or "gemini"
    values["router_model"] = (
        values["router_model"] or db_settings.DEFAULT_GEMINI_ROUTER_MODEL
    )
    for field, default in (
        *db_settings.MODEL_DEFAULTS.items(),
        ("kilo_router_model", db_settings.DEFAULT_KILO_ROUTER_MODEL),
        ("groq_router_model", db_settings.DEFAULT_GROQ_ROUTER_MODEL),
        ("openrouter_router_model", db_settings.DEFAULT_OPENROUTER_ROUTER_MODEL),
    ):
        values[field] = values[field] or default
    values["research_enabled"] = (
        "true" if values["research_enabled"] is True else "false"
    )
    engines = values["search_engines"]
    values["exa_model"] = values["exa_model"] or DEFAULT_EXA_MODEL
    values["search_engines"] = (
        ",".join(str(engine) for engine in engines)
        if isinstance(engines, list)
        else "ddgs,searxng"
    )
    endpoint = values["searxng_url"]
    values["searxng_url"] = (
        external_searxng_url(endpoint) or "" if isinstance(endpoint, str) else ""
    )
    for key, default_count in (
        ("conversation_initial_minutes", DEFAULT_CONTEXT_MINUTES),
        ("conversation_extension_minutes", DEFAULT_CONTEXT_MINUTES),
        ("max_replans", db_settings.DEFAULT_MAX_REPLANS),
    ):
        values[key] = str(values[key] if values[key] != "" else default_count)
    values["windows_output_device"] = values["windows_output_device"] or ""
    locked = locked_fields()
    if os.environ.get("XUPON_DASHBOARD_PROJECT"):
        values["project_id"] = os.environ["XUPON_DASHBOARD_PROJECT"]
    try:
        load_api_key(profiles["tts"])
        key_present = True
    except VoiceError:
        key_present = False
    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
        locked.append("google")
    database = current()
    return {
        "exa_models": list(EXA_MODELS.items()),
        "revisions": db_settings.revision_status(database) if database else [],
        "values": values,
        "locked": locked,
        "key_configured": key_present,
        "tts_provider": values["tts_provider"],
        **{
            field.replace("_api_key", "_key_configured"): field in locked
            or path.is_file()
            for field, path in db_settings.provider_key_paths().items()
        },
        "google_configured": google_configured,
    }


def replace_files(updates: dict[Path, bytes | None]) -> None:
    """Stage every write before publishing and restore earlier files if replacement fails."""
    staged: dict[Path, Path] = {}
    originals: dict[Path, bytes | None] = {}
    applied: list[Path] = []
    try:
        for path, content in updates.items():
            originals[path] = path.read_bytes() if path.exists() else None
            if content is None:
                continue
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                staged[path] = Path(output.name)
                output.write(content)
        for path in updates:
            if path in staged:
                staged[path].replace(path)
            else:
                path.unlink(missing_ok=True)
            applied.append(path)
    except OSError:
        for path in reversed(applied):
            previous = originals[path]
            if previous is None:
                path.unlink(missing_ok=True)
            else:
                replace_files({path: previous})
        raise
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)


def save(
    changes: dict[str, object], validate_api_key: Callable[[str], str]
) -> int | None:
    """Validate a partial edit against runtime rules before updating any installation file."""
    key_paths = db_settings.provider_key_paths()
    if not changes or changes.keys() - (
        PROFILES.keys() | key_paths.keys() | {"api_key"}
    ):
        raise InputError("invalid_settings")
    if set(changes).intersection(locked_fields()):
        raise InputError("locked")
    profiles: dict[str, dict[str, object]] = {}
    fields: dict[str, dict[str, object]] = {}
    updates: dict[Path, bytes | None] = {}
    credentials: list[tuple[str, str]] = []
    for field, raw in changes.items():
        if (
            not isinstance(raw, str)
            or len(raw) > 4096
            or (raw and not raw.isprintable())
        ):
            raise InputError("invalid_settings")
        value = raw.strip()
        if field == "api_key":
            try:
                validate_api_key(value)
            except VoiceError as error:
                raise InputError("invalid_key") from error
            path = os.environ.get("ELEVENLABS_API_KEY_FILE") or str(
                profile("tts").get("api_key_file")
                or "~/.config/xupon/elevenlabs-api-key"
            )
            updates[Path(path).expanduser()] = (value + "\n").encode()
            credentials.append(("credentials", field))
            continue
        if field in key_paths:
            if raw and not re.fullmatch(r"[!-~]+", value):
                raise InputError(
                    "invalid_kilo_key"
                    if field == "kilo_api_key"
                    else "invalid_provider_key"
                )
            updates[key_paths[field]] = (value + "\n").encode() if value else None
            credentials.append(("credentials", field))
            continue
        if field == "stt" and value not in PROVIDER_OPTIONS["stt"]:
            raise InputError("invalid_settings")
        if (
            field == "voice_id"
            and value
            and not re.fullmatch(r"[A-Za-z0-9]{1,128}", value)
        ):
            raise InputError("invalid_settings")
        if (
            field == "project_id"
            and value
            and not re.fullmatch(r"(?:[a-z][a-z0-9-]{4,61}[a-z0-9]|[0-9]+)", value)
        ):
            raise InputError("invalid_settings")
        name, key = PROFILES[field], STORE_KEY.get(field, field)
        parsed = _parse_field(field, value)
        if name not in profiles:
            profiles[name] = profile(name)
        profiles[name][key] = parsed
        fields.setdefault(name, {})[key] = parsed
    if "regional" in profiles:
        load_settings(values=profiles["regional"])
    if changes.keys() & {
        "llm",
        "router",
        "gemini_model",
        "router_model",
        "llm_fallbacks",
        "router_fallbacks",
    }:
        configured = profiles["providers"]
        llm, router, writer, intent = (
            os.environ.get(ENV[key]) or configured.get(key, default)
            for key, default in (
                ("llm", "gemini"),
                ("router", "gemini"),
                ("gemini_model", db_settings.DEFAULT_GEMINI_MODEL),
                ("router_model", db_settings.DEFAULT_GEMINI_ROUTER_MODEL),
            )
        )
        writers = (llm, *parse_fallbacks("llm", configured.get("llm_fallbacks", [])))
        routers = (
            router,
            *parse_fallbacks("router", configured.get("router_fallbacks", [])),
        )
        if "gemini" in writers and "gemini" in routers and writer == intent:
            raise InputError("gemini_models_must_differ")
    database = current()
    if database is None:
        for name, record in profiles.items():
            updates[profile_path(name)] = (
                json.dumps(record, ensure_ascii=False, indent=2) + "\n"
            ).encode()
        replace_files(updates)
        return None

    originals = {
        path: path.read_bytes() if path.is_file() else None for path in updates
    }
    credential_written = False
    try:
        with database.transaction() as conn:
            changed = db_settings.update(conn, database, fields)
            revision = db_settings.audit(conn, changed + credentials, "dashboard")
            replace_files(updates)
            credential_written = bool(updates)
        return revision
    except Exception:
        if credential_written:
            for original_path, previous in originals.items():
                if previous is None:
                    original_path.unlink(missing_ok=True)
                else:
                    replace_files({original_path: previous})
        raise


def _parse_field(field: str, value: str) -> object:
    """Validate the configurable capability value without opening a network connection."""
    if field in FALLBACK_FIELDS:
        try:
            return list(
                parse_fallbacks(
                    FALLBACK_FIELDS[field], value.split(",") if value else []
                )
            )
        except ValueError as error:
            raise InputError("invalid_settings") from error
    choices = (
        ("llm", PROVIDER_OPTIONS["llm"]),
        ("router", PROVIDER_OPTIONS["router"]),
        ("tts_provider", PROVIDER_OPTIONS["tts"]),
        ("tts_model", ("eleven_v3", "eleven_v4")),
        ("speaker_identification", ("none", "elevenlabs", "sherpa_onnx")),
        ("research_enabled", ("true", "false")),
        ("exa_model", tuple(EXA_MODELS)),
        ("max_replans", ("0", "1", "2", "3")),
    )
    if any(field == key and value not in allowed for key, allowed in choices):
        raise InputError("invalid_settings")
    if field == "research_enabled":
        return value == "true"
    if field == "search_engines":
        engines = [item.strip() for item in value.split(",")]
        if any(item not in ENGINE_LABELS for item in engines) or len(
            set(engines)
        ) != len(engines):
            raise InputError("invalid_settings")
        return engines
    if field == "searxng_url" and value:
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or url.port == 0
            or any(char.isspace() for char in value)
        ):
            raise InputError("invalid_settings")
    if field in (
        "router_model",
        "gemini_model",
        *db_settings.MODEL_DEFAULTS,
    ) and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise InputError("invalid_settings")
    if field in (
        "kilo_model",
        "kilo_router_model",
        "groq_router_model",
        "openrouter_router_model",
    ) and not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", value):
        raise InputError("invalid_settings")
    if field == "windows_output_device":
        return value or None
    if field == "max_replans":
        return int(value)
    if field in ("conversation_initial_minutes", "conversation_extension_minutes"):
        minutes = int(value)
        if not 1 <= minutes <= 1440:
            raise InputError("invalid_settings")
        return minutes
    return value
