"""Calendar fields returned by the local transaction and consumed by speech and the terminal."""

import sqlite3
from collections.abc import Callable
from typing import NotRequired, TypeAlias, TypedDict

from xupon.features.calendar.holidays import Holiday


class CalendarEvent(TypedDict):
    """Committed event fields used to identify and announce the affected entry."""

    id: NotRequired[str]
    author_id: NotRequired[str]
    title: str
    date: str
    time: str


class CalendarResult(TypedDict, total=False):
    """Snapshot of an operation's status, affected events, region and reminder availability."""

    created: bool
    event_id: str
    affected_event: CalendarEvent | None
    status: str
    selected_date: str
    scope: str
    created_count: int
    existing_count: int
    removed_count: int
    removal_author: str
    protected_count: int
    candidates: list[CalendarEvent]
    events: list[CalendarEvent]
    holidays: list[Holiday]
    warning: str
    today: str
    timezone: str
    holiday_source: str
    notifications_enabled: bool


CalendarCommit: TypeAlias = Callable[[sqlite3.Connection, CalendarResult], None]
