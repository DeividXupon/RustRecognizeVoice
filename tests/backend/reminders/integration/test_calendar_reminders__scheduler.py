"""Behavior tests for calendar reminders."""

from tests.support.people import populate
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import httpx
from xupon.adapters.notifications.ntfy.delivery import NtfyDelivery
from xupon.features.reminders.scheduler import ReminderScheduler
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import (
    CalendarService,
    CalendarStore,
    validate_arguments,
)
from xupon.features.people.profiles import PeopleStore
from tests.support.calendar_reminders import instant


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [instant("2030-01-01T10:00")]
        self.store = CalendarStore(
            Path(self.folder.name) / "calendar.sqlite3", lambda: self.clock[0]
        )
        self.people = populate(
            PeopleStore(Path(self.folder.name) / "people", lambda: self.clock[0])
        )
        self.service = CalendarService(
            self.store,
            BrasilAPI(httpx.MockTransport(lambda r: httpx.Response(200, json=[]))),
        )
        self.author = {"id": "deivid", "name": "Deivid"}
        self.calls = []
        self.fail = False

        def request(method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return SimpleNamespace(
                status_code=503 if self.fail else 200,
                iter_content=lambda **_: [b'{"error":"Unavailable"}'],
                json=lambda: {
                    "id": "remote-id",
                    "topic": url.split("/")[-2],
                    "time": int(kwargs["headers"]["At"]),
                },
            )

        self.scheduler = ReminderScheduler(
            self.store, self.people, NtfyDelivery(request), lambda: self.clock[0]
        )

    async def create(self):
        return await self.service.execute(
            dict(acao="criar", data="2030-01-10", titulo="Consulta", hora="15:00"),
            author=self.author,
        )

    def confirm(self):
        self.people.update_notifications(
            "deivid", lambda s: s.update(status="confirmed")
        )

    def reminders(self):
        with self.store.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM calendar_reminders ORDER BY due_at"
                )
            ]

    async def test_persisted_schedule_waits_for_confirmed_profile_and_is_idempotent(
        self,
    ) -> None:
        """Given a persistent reminder queue,
        When the scheduler runs repeatedly before and after profile confirmation,
        Then only confirmed recipients are scheduled, once.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L72-L89
        """
        await self.create()
        self.assertEqual(len(self.reminders()), 6)
        await self.create()
        self.assertEqual(len(self.reminders()), 6)
        self.scheduler.tick()
        self.assertEqual(self.calls, [])
        self.confirm()
        self.scheduler.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertIn(
            "/" + self.people.get("deivid")["notifications"]["topic"] + "/xupon-",
            self.calls[0][1],
        )
        self.assertEqual(self.reminders()[0]["status"], "scheduled")
        self.scheduler.tick()
        self.assertEqual(len(self.calls), 1)
        self.clock[0] = instant("2030-01-02T13:00")
        self.scheduler.tick()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.reminders()[0]["status"], "elapsed")

    async def test_deleting_event_cancels_remote_schedule_and_all_local_future_jobs(
        self,
    ) -> None:
        """Given a persistent reminder queue,
        When the associated event is removed,
        Then future local jobs and remote schedules are cancelled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L91-L100
        """
        await self.create()
        self.confirm()
        self.scheduler.tick()
        result = await self.service.execute(
            dict(acao="remover_todos", escopo="agenda", data="2030-01-10"),
            author=self.author,
        )
        self.assertEqual(result["removed_count"], 1)
        self.scheduler.tick()
        self.assertEqual([c[0] for c in self.calls], ["POST", "DELETE"])
        self.assertEqual(self.calls[0][1], self.calls[1][1])
        self.assertTrue(all(r["status"] == "cancelled" for r in self.reminders()))

    async def test_network_failure_retries_same_sequence_without_losing_persistent_job(
        self,
    ) -> None:
        """Given a persistent reminder queue,
        When a publish attempt fails,
        Then the job survives and retries with the same sequence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L102-L114
        """
        await self.create()
        self.confirm()
        self.fail = True
        self.scheduler.tick()
        first = self.calls[0][1]
        self.assertEqual(self.reminders()[0]["status"], "sending")
        self.clock[0] += 16
        self.fail = False
        restarted = ReminderScheduler(
            CalendarStore(self.store.path),
            self.people,
            self.scheduler.delivery,
            lambda: self.clock[0],
        )
        restarted.tick()
        self.assertEqual(self.calls[-1][1], first)
        self.assertEqual(self.reminders()[0]["status"], "scheduled")

    async def test_deletion_during_publish_is_not_overwritten_by_success_response(
        self,
    ) -> None:
        """Given a persistent reminder queue,
        When the event is deleted during publication,
        Then a late success cannot restore its schedule.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L116-L129
        """
        await self.create()
        self.confirm()
        original = self.scheduler.delivery.request

        def remove_while_sending(method, url, **kwargs):
            if method == "POST":
                self.store.apply_and_read(
                    validate_arguments(
                        dict(acao="remover_todos", escopo="agenda", data="2030-01-10")
                    ),
                    author=self.author,
                )
            return original(method, url, **kwargs)

        self.scheduler.delivery.request = remove_while_sending
        self.scheduler.tick()
        self.assertEqual(self.reminders()[0]["status"], "cancel_pending")
        self.scheduler.tick()
        self.assertEqual([c[0] for c in self.calls], ["POST", "DELETE"])
        self.assertTrue(all(r["status"] == "cancelled" for r in self.reminders()))

    async def test_missed_times_are_not_sent_in_a_burst_after_restart(self) -> None:
        """Given a persistent reminder queue,
        When the scheduler restarts after several reminders were due,
        Then missed reminders are not delivered in a burst.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L131-L137
        """
        await self.create()
        self.confirm()
        self.clock[0] = instant("2030-01-11T12:00")
        self.scheduler.tick()
        self.assertEqual(self.calls, [])
        self.assertTrue(all(r["status"] == "missed" for r in self.reminders()))

    async def test_old_unowned_events_are_not_assigned_to_someone_automatically(
        self,
    ) -> None:
        """Given a persistent reminder queue,
        When legacy events have no owner,
        Then the scheduler leaves them unassigned.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_calendar_reminders.py#L139-L144
        """
        await self.service.execute(
            dict(acao="criar", data="2030-01-10", titulo="Antigo")
        )
        self.confirm()
        self.scheduler.tick()
        self.assertEqual(self.reminders(), [])
        self.assertEqual(self.calls, [])
