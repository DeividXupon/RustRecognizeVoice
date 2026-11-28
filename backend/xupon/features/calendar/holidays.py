"""Represent holiday records independently of the configured regional data source."""
from typing import Protocol, TypedDict

from xupon.features.calendar.events import CalendarError, parse_date


class Holiday(TypedDict):
    """The ISO date and display name of one observed regional holiday."""
    date: str
    name: str


class HolidaySourceUnavailable(Exception):
    """Signals a temporary provider failure so the calendar can use cached dates."""
    pass


class HolidaySource(Protocol):
    """Describe a regional holiday source and the years it can supply."""
    @property
    def name(self) -> str:
        """Stable provider key used to identify cached records."""
        ...
    @property
    def region(self) -> str:
        """Regional code used to isolate holiday caches."""
        ...
    async def fetch(self, year: int) -> list[Holiday]:
        """Return normalized holidays for one year or raise a provider failure."""
        ...


def holiday(day: object, name: object, year: int) -> Holiday:
    """Validate the date, year and printable name before adding a holiday record."""
    parsed = parse_date(day)
    if (parsed.year != year or not isinstance(name, str) or not 1 <= len(name.strip()) <= 160
            or not name.isprintable()):
        raise CalendarError("Invalid holiday record")
    return {"date": parsed.isoformat(), "name": name.strip()}
