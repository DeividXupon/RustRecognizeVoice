"""Drive the calendar panel against the packaged worker and a temporary SQLite agenda."""

from datetime import datetime, timedelta, timezone

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney
from xupon.features.calendar.events import validate_arguments
from xupon.features.calendar.sqlite_store import CalendarStore


class CalendarJourney(TerminalJourney):
    """Check the user-visible calendar workflow in the packaged application."""

    def test_calendar_navigation(self) -> None:
        """Given a streaming terminal with a synthetic wake detector and saved events
        on consecutive dates in a temporary SQLite agenda,
        When the user opens the calendar, moves one day forward and returns,
        Then the panel shows the selected day's event and removes the previous day's title.

        Source: docs/guides/features.md#people-calendar-and-reminders
        """
        store = CalendarStore(self.root / "data/calendar/calendar.sqlite3")
        today = datetime.now(timezone.utc).date()
        for delta in range(3):
            date = (today + timedelta(days=delta)).isoformat()
            store.apply_and_read(
                validate_arguments(
                    {"acao": "criar", "data": date, "titulo": f"Agenda {date}"}
                )
            )
        with Terminal(
            [
                self.binary,
                "--python",
                str(self.voice_python()),
                "--no-transcription",
                "--pipeline",
                "streaming",
            ],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("FixtureSpeaker")
            term.key(b"c")
            term.until(
                "a seeded event on the initial date",
                lambda: any(
                    f"Agenda {day}" in "\n".join(term.screen.display)
                    for day in (today, today + timedelta(days=1))
                ),
            )
            # Read the actual first day, including a midnight rollover during startup.
            visible = "\n".join(term.screen.display)
            first = next(
                day
                for day in (today, today + timedelta(days=1))
                if f"Agenda {day}" in visible
            )
            second = first + timedelta(days=1)
            term.key(b"\x1b[C")
            term.shows(f"Agenda {second}", absent=f"Agenda {first}")
            term.key(b"\x1b[D")
            term.shows(f"Agenda {first}", absent=f"Agenda {second}")
            term.quit()
