"""Behavior tests for calendar reminders."""

from datetime import datetime
import unittest
from xupon.features.reminders.scheduler import ZONE, reminder_times
from tests.support.calendar_reminders import instant


class ReminderTimesTests(unittest.TestCase):
    def test_all_offsets_and_optional_hour_are_in_sao_paulo(self) -> None:
        """Given an event in the household time zone,
        When notification times are generated,
        Then day offsets use São Paulo local noon and timed events also receive an hourly offset.

        Source: docs/guides/features.md#people-calendar-and-reminders
        """
        rows = reminder_times("2030-01-20", "15:30", instant("2030-01-01T10:00"))
        self.assertEqual(
            [
                (slot, datetime.fromtimestamp(due, ZONE).isoformat())
                for slot, due in rows
            ],
            [
                ("day-8", "2030-01-12T12:00:00-03:00"),
                ("day-5", "2030-01-15T12:00:00-03:00"),
                ("day-3", "2030-01-17T12:00:00-03:00"),
                ("day-2", "2030-01-18T12:00:00-03:00"),
                ("day-1", "2030-01-19T12:00:00-03:00"),
                ("hour-3", "2030-01-20T12:30:00-03:00"),
            ],
        )
        self.assertNotIn(
            "hour-3",
            dict(reminder_times("2030-01-20", "", instant("2030-01-01T10:00"))),
        )

    def test_strict_eight_five_day_thresholds_and_no_past_reminders(self) -> None:
        """Given an event in the household time zone,
        When the event is near the creation date,
        Then the eight- and five-day cutoffs are strict and past times are excluded.

        Source: docs/guides/features.md#people-calendar-and-reminders
        """
        rows = reminder_times("2030-01-20", "", instant("2030-01-12T10:00"))
        self.assertNotIn("day-8", dict(rows))
        self.assertIn("day-5", dict(rows))
        rows = reminder_times("2030-01-20", "", instant("2030-01-15T10:00"))
        self.assertNotIn("day-5", dict(rows))
        rows = reminder_times("2030-01-20", "15:00", instant("2030-01-19T13:00"))
        self.assertEqual([r[0] for r in rows], ["hour-3"])
        self.assertEqual(
            reminder_times("2030-01-20", "15:00", instant("2030-01-20T14:00")), []
        )

    def test_three_hour_notice_can_cross_midnight_and_year(self) -> None:
        """Given an event in the household time zone,
        When a timed event occurs early on New Year's Day,
        Then the three-hour reminder can fall in the preceding year.

        Source: docs/guides/features.md#people-calendar-and-reminders
        """
        rows = reminder_times("2030-01-01", "01:00", instant("2029-12-31T15:00"))
        self.assertEqual(rows, [("hour-3", int(instant("2029-12-31T22:00")))])
