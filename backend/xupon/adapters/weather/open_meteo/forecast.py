"""Fetch and normalize weather data from the public Open-Meteo forecast and geocoding endpoints."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TypeGuard

import httpx

from xupon.bootstrap.regional import message, regional
from xupon.features.weather.forecast import WeatherError, validate_arguments
from xupon.storage.provider_details import ProviderFailure, response_body
from xupon.storage.spans import measure

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"


def condition(code: object) -> str:
    """Map a WMO weather code to the localized condition label with an unknown fallback."""
    if code == 0:
        return message("weather.clear")
    if code in (1, 2):
        return message("weather.partly_cloudy")
    if code == 3:
        return message("weather.overcast")
    if code in (45, 48):
        return message("weather.fog")
    if code in (51, 53, 55, 56, 57):
        return message("weather.drizzle")
    if code in (61, 63, 65, 66, 67):
        return message("weather.rain")
    if code in (71, 73, 75, 77, 85, 86):
        return message("weather.snow")
    if code in (80, 81, 82):
        return message("weather.showers")
    if code in (95, 96, 99):
        return message("weather.thunderstorms")
    return message("weather.unknown")


def number(value: object) -> float | None:
    """Accept only finite JSON numbers, excluding booleans."""
    return (
        value
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        else None
    )


def label(value: object) -> str:
    """Bound and sanitize a provider-supplied place or timestamp label."""
    return "".join(c for c in str(value or "") if c.isprintable())[:160]


def weather_code(value: object) -> int | None:
    """Accept integer WMO codes in the provider's supported range."""
    return value if type(value) is int and 0 <= value <= 99 else None


class OpenMeteo:
    """Resolve a location and fetch its forecast in the household's units."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Allow an injected HTTP transport for deterministic provider tests."""
        self.transport = transport

    @measure("open-meteo", "weather")
    async def forecast(self, args: dict[str, object]) -> dict[str, object]:
        """Geocode the requested place, validate coordinates and normalize forecast data under a single deadline."""
        city, country, offset = validate_arguments(args)
        prefs = regional()
        if not city:
            city = prefs.weather_location
            if not city:
                raise WeatherError(message("weather.ask_city", spoken=True))
            location_parts = city.rsplit(",", 1)
            if len(location_parts) == 2 and re.fullmatch(
                r"[A-Za-z]{2}", location_parts[1].strip()
            ):
                city, country = (
                    location_parts[0].strip(),
                    location_parts[1].strip().upper(),
                )
        imperial = prefs.units == "imperial"
        try:
            async with asyncio.timeout(20):
                async with httpx.AsyncClient(
                    transport=self.transport,
                    timeout=httpx.Timeout(8, connect=4),
                    follow_redirects=False,
                ) as client:
                    params: dict[str, str | int | float] = {
                        "name": city,
                        "count": 1,
                        "language": prefs.ui_language.split("-")[0],
                        "format": "json",
                    }
                    if country:
                        params["countryCode"] = country
                    geo = await self._get(client, GEOCODING_URL, params)
                    results = geo.get("results")
                    if not results:
                        raise WeatherError(message("weather.not_found", spoken=True))
                    if not isinstance(results, list) or not isinstance(
                        results[0], dict
                    ):
                        raise WeatherError(
                            message("weather.invalid_location", spoken=True)
                        )
                    location = results[0]
                    lat, lon = (
                        number(location.get("latitude")),
                        number(location.get("longitude")),
                    )
                    if (
                        lat is None
                        or lon is None
                        or not -90 <= lat <= 90
                        or not -180 <= lon <= 180
                    ):
                        raise WeatherError(
                            message("weather.invalid_location", spoken=True)
                        )
                    data = await self._get(
                        client,
                        FORECAST_URL,
                        {
                            "latitude": lat,
                            "longitude": lon,
                            "timezone": "auto",
                            "forecast_days": 16,
                            "temperature_unit": "fahrenheit" if imperial else "celsius",
                            "wind_speed_unit": "mph" if imperial else "kmh",
                            "precipitation_unit": "inch" if imperial else "mm",
                            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,weather_code,wind_speed_10m",
                            "hourly": "temperature_2m,precipitation_probability,weather_code,uv_index,is_day",
                            "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max,precipitation_probability_max",
                        },
                    )
                    result = normalize(data, location, offset)
                    result.update(
                        units=prefs.units,
                        temperature_unit="°F" if imperial else "°C",
                        wind_unit="mph" if imperial else "km/h",
                    )
                    return result
        except WeatherError:
            raise
        except (httpx.HTTPError, TimeoutError) as error:
            raise WeatherError(message("weather.unavailable", spoken=True)) from error
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
        ) as error:
            raise WeatherError(message("weather.invalid_data", spoken=True)) from error

    @staticmethod
    async def _get(
        client: httpx.AsyncClient, url: str, params: Mapping[str, str | int | float]
    ) -> dict[str, object]:
        """Require a successful JSON object without a provider error indication."""
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise WeatherError(message("weather.request_failed", spoken=True))
        if data.get("error"):
            raise WeatherError(
                message("weather.request_failed", spoken=True)
            ) from ProviderFailure(
                {
                    "reason": "provider_error",
                    **response_body(response, response.content),
                }
            )
        return data


def _time_axis(value: object) -> TypeGuard[list[str]]:
    """Require a string timestamp per time slot so index-aligned measurements share a time axis."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def normalize(
    data: Mapping[str, object], location: Mapping[str, object], offset: int
) -> dict[str, object]:
    """Align current, hourly and daily forecasts to local time and the requested day offset."""
    current = data["current"]
    hourly, daily = data["hourly"], data["daily"]
    if (
        not isinstance(current, dict)
        or not isinstance(hourly, dict)
        or not isinstance(daily, dict)
    ):
        raise WeatherError(message("weather.invalid_data", spoken=True))
    instant, hours_axis, days_axis = (
        current.get("time"),
        hourly.get("time"),
        daily.get("time"),
    )
    if (
        not isinstance(instant, str)
        or not _time_axis(hours_axis)
        or not _time_axis(days_axis)
    ):
        raise WeatherError(message("weather.invalid_data", spoken=True))
    now = datetime.fromisoformat(instant)
    selected = (now.date() + timedelta(days=offset)).isoformat()

    def value(block: Mapping[str, object], key: str, index: int) -> object:
        """Read an optional series entry, using None for missing or short arrays."""
        values = block.get(key, [])
        if not isinstance(values, list):
            raise WeatherError(message("weather.invalid_data", spoken=True))
        return values[index] if index < len(values) else None

    days = []
    for i, date in enumerate(days_axis):
        code = weather_code(value(daily, "weather_code", i))
        days.append(
            {
                "date": date,
                "minimum": number(value(daily, "temperature_2m_min", i)),
                "maximum": number(value(daily, "temperature_2m_max", i)),
                "probability": number(value(daily, "precipitation_probability_max", i)),
                "uv_index": number(value(daily, "uv_index_max", i)),
                "sunrise": label(value(daily, "sunrise", i)),
                "sunset": label(value(daily, "sunset", i)),
                "condition": condition(code),
                "code": code,
            }
        )
    if selected not in [day["date"] for day in days]:
        raise WeatherError(message("weather.no_day", spoken=True))
    hours = []
    probability, uv = None, None
    for i, time in enumerate(hours_axis):
        moment = datetime.fromisoformat(time)
        if moment.replace(minute=0) == now.replace(minute=0, second=0, microsecond=0):
            probability = number(value(hourly, "precipitation_probability", i))
            uv = number(value(hourly, "uv_index", i))
        if time[:10] == selected:
            code = weather_code(value(hourly, "weather_code", i))
            hours.append(
                {
                    "time": time,
                    "temperature": number(value(hourly, "temperature_2m", i)),
                    "probability": number(
                        value(hourly, "precipitation_probability", i)
                    ),
                    "condition": condition(code),
                    "code": code,
                    "is_day": value(hourly, "is_day", i) == 1,
                }
            )
    names = list(
        dict.fromkeys(
            filter(
                None, (label(location.get(k)) for k in ("name", "admin1", "country"))
            )
        )
    )
    return {
        "location": ", ".join(names),
        "timezone": label(data.get("timezone")),
        "updated_at": instant,
        "selected_date": selected,
        "temperature": number(current.get("temperature_2m")),
        "apparent_temperature": number(current.get("apparent_temperature")),
        "humidity": number(current.get("relative_humidity_2m")),
        "wind_speed": number(current.get("wind_speed_10m")),
        "probability": probability,
        "uv_index": uv,
        "condition": condition(current.get("weather_code")),
        "code": weather_code(current.get("weather_code")),
        "is_day": current.get("is_day") == 1,
        "hourly": hours,
        "daily": days,
        "source": "https://open-meteo.com/",
    }
