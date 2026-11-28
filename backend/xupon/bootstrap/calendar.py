"""Connect the local calendar to the national holiday source for the configured region."""
from xupon.bootstrap.regional import regional
from xupon.features.calendar.service import CalendarService


def calendar_service() -> CalendarService:
    """Construct the calendar with its configured regional holiday source."""
    from xupon.adapters.holidays.brasilapi.source import BrasilAPI
    source = BrasilAPI() if regional().holiday_region == BrasilAPI.region else None
    return CalendarService(holiday_source=source)
