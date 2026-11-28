"""Synthetic fixtures for calendar reminders scenarios."""

from datetime import datetime
from xupon.features.reminders.scheduler import ZONE


def instant(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZONE).timestamp()
