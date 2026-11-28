"""Synthetic fixtures for weather scenarios."""

from datetime import datetime, timedelta


def forecast_payload():
    start = datetime(2026, 11, 23)
    hours = [
        (start + timedelta(hours=i)).isoformat(timespec="minutes")
        for i in range(16 * 24)
    ]
    days = [(start + timedelta(days=i)).date().isoformat() for i in range(16)]
    return dict(
        timezone="America/Sao_Paulo",
        current=dict(
            time="2026-11-23T15:15",
            temperature_2m=24.2,
            apparent_temperature=26.0,
            relative_humidity_2m=74,
            is_day=1,
            weather_code=2,
            wind_speed_10m=24,
        ),
        hourly=dict(
            time=hours,
            temperature_2m=[24] * len(hours),
            precipitation_probability=[10] * len(hours),
            weather_code=[2] * len(hours),
            uv_index=[5.2] * len(hours),
            is_day=[int(6 <= i % 24 < 18) for i in range(len(hours))],
        ),
        daily=dict(
            time=days,
            temperature_2m_min=[19] * 16,
            temperature_2m_max=[28] * 16,
            precipitation_probability_max=[80] * 16,
            weather_code=[80] * 16,
            sunrise=[day + "T05:15" for day in days],
            sunset=[day + "T18:00" for day in days],
            uv_index_max=[10] * 16,
        ),
    )
