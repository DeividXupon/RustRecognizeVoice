"""Fetch the BrasilAPI national calendar and translate its rows into dated holiday names."""

import asyncio

import httpx

from xupon.features.calendar.events import CalendarError
from xupon.features.calendar.holidays import Holiday, HolidaySourceUnavailable, holiday
from xupon.storage.spans import measure


class BrasilAPI:
    """Supply national Brazilian holidays for the calendar's region-specific cache."""

    name = "BrasilAPI"
    region = "BR"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """Accept an optional HTTP transport for offline provider tests."""
        self.transport = transport

    @measure("brasilapi", "holidays")
    async def fetch(self, year: int) -> list[Holiday]:
        """Fetch and validate records for one year. Report provider failure separately from an empty calendar."""
        try:
            async with (
                asyncio.timeout(6),
                httpx.AsyncClient(
                    transport=self.transport,
                    timeout=httpx.Timeout(5, connect=3),
                    follow_redirects=False,
                ) as client,
            ):
                response = await client.get(
                    f"https://brasilapi.com.br/api/feriados/v1/{year}"
                )
                response.raise_for_status()
                rows: object = response.json()
                if not isinstance(rows, list) or len(rows) > 100:
                    raise ValueError("Invalid holiday list")
                records = []
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("Invalid holiday row")
                    records.append(holiday(row.get("date"), row.get("name"), year))
                return sorted(records, key=lambda record: record["date"])
        except (httpx.HTTPError, TimeoutError, ValueError, CalendarError) as error:
            raise HolidaySourceUnavailable from error
