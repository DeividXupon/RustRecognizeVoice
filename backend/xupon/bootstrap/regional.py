"""Read installation preferences at startup and localize Xupon-owned messages."""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from xupon.storage.configuration import profile as stored_profile

ROOT = Path(
    os.environ.get("XUPON_ROOT") or Path(__file__).resolve().parents[3]
).resolve()
Language = Literal["en", "pt-BR"]
UnitSystem = Literal["metric", "imperial"]


@dataclass(frozen=True, slots=True)
class RegionalSettings:
    """Locale, time zone, weather and holiday geography are independent."""

    ui_language: Language
    speech_language: str
    timezone: str
    holiday_region: str
    weather_location: str
    units: UnitSystem

    @property
    def speech_code(self) -> str:
        """Return the base speech language used by providers expecting a two-letter code."""
        return self.speech_language.split("-")[0]

    @property
    def speech_country(self) -> str | None:
        """Return the optional two-letter country for region-aware web searches."""
        _, separator, country = self.speech_language.rpartition("-")
        return country if separator and len(country) == 2 else None

    @property
    def speech_catalog(self) -> Language:
        """Select the available catalog for spoken messages independently of the UI language."""
        return "pt-BR" if self.speech_code == "pt" else "en"


def host_timezone() -> str:
    """Discover the host time zone for new households and provide a usable fallback."""
    guesses = [os.environ.get("TZ", "")]
    try:
        guesses.append(
            Path("/etc/localtime").resolve().as_posix().split("/zoneinfo/", 1)[1]
        )
    except (OSError, IndexError):
        pass
    try:
        guesses.append(Path("/etc/timezone").read_text().strip())
    except OSError:
        pass
    for guess in guesses:
        try:
            ZoneInfo(guess)
        except (ZoneInfoNotFoundError, ValueError):
            continue
        return guess
    return "UTC"


def load_settings(
    config_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    *,
    values: dict[str, object] | None = None,
) -> RegionalSettings:
    """Resolve independent UI language, speech language, region, time zone, location and units."""
    env = os.environ if env is None else env
    stored = (
        values
        if values is not None
        else stored_profile("regional")
        if config_dir is None
        else None
    )
    config_dir = (
        config_dir or Path(env.get("XUPON_CONFIG_DIR") or ROOT / "config").expanduser()
    )
    profile = config_dir / "regional.json"
    payload: object = (
        stored
        if stored is not None
        else (
            json.loads(profile.read_text(encoding="utf-8")) if profile.is_file() else {}
        )
    )
    if stored is None and not profile.exists() and (config_dir / "tts.json").is_file():
        # Direct launches bypass setup. Existing Portuguese homes keep their original defaults.
        try:
            previous: object = json.loads(
                (config_dir / "tts.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            previous = None
        if isinstance(previous, dict) and previous.get("language_code") in (
            "pt",
            "pt-BR",
        ):
            payload = {
                "ui_language": "pt-BR",
                "speech_language": "pt-BR",
                "timezone": "America/Sao_Paulo",
                "weather_location": "São Paulo, BR",
                "holiday_region": "BR",
                "units": "metric",
            }
    if not isinstance(payload, dict):
        raise ValueError("regional.json must be an object")

    def setting(name: str, fallback: str) -> str:
        """Resolve one regional setting using its environment and file precedence."""
        value: object = env.get(f"XUPON_{name.upper()}") or payload.get(name, fallback)
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text")
        return value.strip()

    ui_input = setting("ui_language", "en").replace("_", "-").lower()
    ui = {
        "en": "en",
        "en-us": "en",
        "en-gb": "en",
        "pt": "pt-BR",
        "pt-br": "pt-BR",
    }.get(ui_input)
    speech = setting("speech_language", "en-US")
    timezone = setting("timezone", "auto")
    region = setting("holiday_region", "").upper()
    city = setting("weather_location", "")
    units = setting("units", "metric")
    if ui not in ("en", "pt-BR"):
        raise ValueError("ui_language must be en or pt-BR")
    if not re.fullmatch(
        r"[a-z]{2,3}(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}|[0-9]{3}))?", speech
    ):
        raise ValueError("speech_language must be a language tag, e.g. en-US or pt-BR")
    if timezone == "auto":
        timezone = host_timezone()
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError("timezone must be an IANA zone, e.g. Europe/London") from error
    if region and not re.fullmatch(r"[A-Z]{2}", region):
        raise ValueError("holiday_region must be a two-letter country code")
    if len(city) > 160 or (city and not city.isprintable()):
        raise ValueError(
            "weather_location must be a printable city name of up to 160 characters"
        )
    if units not in ("metric", "imperial"):
        raise ValueError("units must be metric or imperial")
    return RegionalSettings(
        cast(Language, ui), speech, timezone, region, city, cast(UnitSystem, units)
    )


@lru_cache(maxsize=1)
def regional() -> RegionalSettings:
    """Reuse the effective household settings within this process."""
    return load_settings()


@lru_cache(maxsize=2)
def catalog(language: Language) -> dict[str, str]:
    """Load the requested message catalog for formatting localized output."""
    relative = Path("locales") / f"{language}.json"
    resources = os.environ.get("XUPON_RESOURCES")
    if resources:
        path = Path(resources) / relative
    else:
        # The snapshot puts locales beside xupon/. A checkout keeps them one level above backend/.
        package_root = Path(__file__).resolve().parents[2]
        path = next(
            (
                root / relative
                for root in (ROOT, package_root)
                if (root / relative).is_file()
            ),
            package_root.parent / relative,
        )
    values: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in values.items()
    ):
        raise ValueError(f"Invalid {language} catalog")
    return cast(dict[str, str], values)


def message(key: str, *, spoken: bool = False, **fields: object) -> str:
    """Format a catalog entry with supplied fields, selecting spoken or display language explicitly."""
    prefs = regional()
    language = prefs.speech_catalog if spoken else prefs.ui_language
    return catalog(language)[key].format(**fields)
