"""Read public installation settings and atomically replace edited profile files."""

import json
import os
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

from xupon.bootstrap.regional import load_settings
from xupon.voice_interaction.speech_output.ports import VoiceError

REGIONAL = ("ui_language", "speech_language", "timezone", "weather_location", "units")
PROFILES = {
    **dict.fromkeys(REGIONAL, "regional"),
    "stt": "providers",
    "voice_id": "tts",
    "project_id": "cloud",
}
ENV = {
    **{k: f"XUPON_{k.upper()}" for k in REGIONAL},
    "stt": "XUPON_STT_PROVIDER",
    "voice_id": "XUPON_TTS_VOICE_ID",
    "project_id": "GOOGLE_CLOUD_PROJECT",
    "api_key": "ELEVENLABS_API_KEY",
}
PRIVATE_ADC = Path("data/dashboard/google/application_default_credentials.json")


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


def settings(load_api_key: Callable[[Mapping[str, object]], str]) -> dict[str, object]:
    """Return displayable settings and override flags, omitting key and credential contents."""
    profiles = {n: profile(n) for n in set(PROFILES.values())}
    values = {
        k: os.environ.get(ENV[k]) or profiles[n].get(k, "") for k, n in PROFILES.items()
    }
    locked = locked_fields()
    if os.environ.get("XUPON_DASHBOARD_PROJECT"):
        values["project_id"] = os.environ["XUPON_DASHBOARD_PROJECT"]
    try:
        load_api_key(profiles["tts"])
        key = True
    except VoiceError:
        key = False
    default_adc = (
        Path(os.environ.get("CLOUDSDK_CONFIG", "~/.config/gcloud")).expanduser()
        / PRIVATE_ADC.name
    )
    external = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if external:
        locked.append("google")
    return {
        "values": values,
        "locked": locked,
        "key_configured": key,
        "google_configured": Path(external).is_file()
        if external
        else PRIVATE_ADC.is_file() or default_adc.is_file(),
    }


def replace_files(updates: dict[Path, bytes]) -> None:
    """Stage every write before publishing and restore earlier files if replacement fails."""
    staged: dict[Path, Path] = {}
    originals: dict[Path, bytes | None] = {}
    applied: list[Path] = []
    try:
        for path, content in updates.items():
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            originals[path] = path.read_bytes() if path.exists() else None
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                staged[path] = Path(output.name)
                output.write(content)
        for path, temp in staged.items():
            temp.replace(path)
            applied.append(path)
    except OSError:
        for path in reversed(applied):
            previous = originals[path]
            if previous is None:
                path.unlink()
            else:
                replace_files({path: previous})
        raise
    finally:
        for temp in staged.values():
            temp.unlink(missing_ok=True)


def save(changes: dict[str, object], validate_api_key: Callable[[str], str]) -> None:
    """Validate a partial edit against runtime rules before updating any installation file."""
    if not changes or changes.keys() - ENV.keys():
        raise InputError("invalid_settings")
    if set(changes).intersection(locked_fields()):
        raise InputError("locked")
    profiles: dict[str, dict[str, object]] = {}
    updates: dict[Path, bytes] = {}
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
                profile("tts")["api_key_file"]
            )
            updates[Path(path).expanduser()] = (value + "\n").encode()
            continue
        if field == "stt" and value not in ("elevenlabs", "google"):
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
        name = PROFILES[field]
        if name not in profiles:
            profiles[name] = profile(name)
        profiles[name][field] = value
    if "regional" in profiles:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "regional.json").write_text(
                json.dumps(profiles["regional"])
            )
            load_settings(Path(folder), os.environ)
    for name, record in profiles.items():
        updates[profile_path(name)] = (
            json.dumps(record, ensure_ascii=False, indent=2) + "\n"
        ).encode()
    replace_files(updates)
