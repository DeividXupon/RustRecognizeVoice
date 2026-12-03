"""Validate local forecasts requested by the conversation's weather tool."""

import re
from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message as localized, regional

FUNCTION = "consultar_clima"
DECLARATION: dict[str, object] = {
    "name": FUNCTION,
    "description": localized("forecast.query_open_meteo_for_current_conditions"),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "local": {
                "type": "STRING",
                "description": localized(
                    "forecast.city_optionally_followed_by_a_state"
                ),
            },
            "pais": {
                "type": "STRING",
                "description": localized("forecast.two_letter_iso_country_code_only"),
            },
            "dias_a_frente": {
                "type": "INTEGER",
                "description": localized("forecast.days_ahead_0_today_1_tomorrow"),
            },
        },
        "required": ["local", "dias_a_frente"],
    },
}
INSTRUCTION = (
    " Use consultar_clima for forecasts. If the user gives no location, use the configured weather city. "
    "Without a configured city, ask which city to look up. Resolve explicit references from conversation history. "
    "Open-Meteo provides today and up to 15 days ahead, in the city's time zone. Wait for the tool response. "
    "Use its units and date, keep current and daily statistics distinct, and treat missing values as unknown."
)


class WeatherError(RuntimeError):
    """A localized forecast or argument failure that can be spoken."""

    pass


def instruction() -> str:
    """Include the current regional clock and configured default place in the weather tool's instructions."""
    now = datetime.now(ZoneInfo(regional().timezone))
    return (
        INSTRUCTION
        + f" Current time: {now.isoformat(timespec='minutes')}. Configured city: {regional().weather_location or 'none'}."
    )


def validate_arguments(args: object) -> tuple[str, str, int]:
    """Normalize place, optional ISO country and zero-based day offset before contacting a provider."""
    if (
        not isinstance(args, dict)
        or not {"local", "dias_a_frente"} <= set(args)
        or set(args) - {"local", "pais", "dias_a_frente"}
        or not isinstance(args["local"], str)
        or len(args["local"]) > 160
        or any(not c.isprintable() for c in args["local"])
        or type(args["dias_a_frente"]) is not int
        or not 0 <= args["dias_a_frente"] <= 15
        or not isinstance(args.get("pais", ""), str)
        or not re.fullmatch(r"(?:[A-Za-z]{2})?", args.get("pais", ""))
    ):
        raise WeatherError(localized("weather.invalid_arguments", spoken=True))
    return args["local"].strip(), args.get("pais", "").upper(), args["dias_a_frente"]


def forecast_evidence(result: Mapping[str, object]) -> dict[str, object]:
    """Project the selected date for the writer while preserving the full panel result."""
    selected = result.get("selected_date")
    if not isinstance(selected, str) or not selected:
        return dict(result)
    evidence = dict(result)
    for series, timestamp in (("daily", "date"), ("hourly", "time")):
        if isinstance(rows := result.get(series), list):
            evidence[series] = [
                row
                for row in rows
                if isinstance(row, dict)
                and isinstance(value := row.get(timestamp), str)
                and value[:10] == selected
            ]
    updated = result.get("updated_at")
    if not isinstance(updated, str) or updated[:10] != selected:
        for key in (
            "temperature",
            "apparent_temperature",
            "humidity",
            "wind_speed",
            "probability",
            "uv_index",
            "condition",
            "code",
            "is_day",
        ):
            evidence.pop(key, None)
    return evidence
