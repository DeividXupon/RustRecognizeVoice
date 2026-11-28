"""Behavior tests for ntfy settings."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock
import httpx
from tests.support.people import populate, recording_publisher
from xupon.adapters.notifications.ntfy.onboarding import NtfyTestPublisher
from xupon.features.people.profiles import PeopleError, PeopleStore
from xupon.features.reminders.delivery import DeliveryError
from xupon.features.reminders.onboarding import NtfyOnboarding
from xupon.features.reminders.settings import NtfySettings


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [2000.0]
        self.store = populate(
            PeopleStore(Path(self.folder.name), clock=lambda: self.clock[0])
        )
        self.sent = []
        self.notifications = NtfyOnboarding(
            self.store, recording_publisher(self.sent), lambda: self.clock[0]
        )
        self.settings = NtfySettings(self.store, self.notifications)

    async def test_opening_and_refreshing_do_not_send_tests_or_confirm_profiles(
        self,
    ) -> None:
        """Given a personal notification panel,
        When the panel opens or refreshes,
        Then no test notification or profile confirmation occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L28-L34
        """
        for _ in range(2):
            data, message = await self.settings.execute("view")
            self.assertEqual(data["people"], [])
            self.assertFalse(any(p["can_confirm"] for p in data["people"]))
            self.assertIn("de quem", message)
        self.assertEqual(self.sent, [])

    async def test_screen_only_returns_requested_person_and_has_no_intermediate_profile_state(
        self,
    ) -> None:
        """Given a personal notification panel,
        When a person is selected,
        Then only that person's settings are returned without intermediate profile state.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L36-L48
        """
        data, _ = await self.settings.execute("view", "deivid")
        self.assertEqual([p["id"] for p in data["people"]], ["deivid"])
        self.assertRegex(data["people"][0]["topic"], r"^xupon-deivid-[0-9]{6}$")
        await self.settings.execute("test", "deivid")
        state = self.store.get("deivid")["notifications"]
        self.assertEqual(set(state), {"topic"})
        self.assertNotIn("pending", (self.store.directory / "deivid.md").read_text())
        self.assertEqual(self.store.notification_test("deivid")["status"], "scheduled")
        self.clock[0] = 2601
        await self.settings.execute("confirm", "deivid")
        self.assertEqual(
            self.store.get("deivid")["notifications"]["status"], "confirmed"
        )
        self.assertNotIn("scheduled_for", self.store.get("deivid")["notifications"])

    async def test_test_button_schedules_once_and_receipt_button_checks_due_time(
        self,
    ) -> None:
        """Given a personal notification panel,
        When the test and receipt buttons are pressed,
        Then one test is scheduled and confirmation checks its due time.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L50-L66
        """
        data, _ = await self.settings.execute("test", "jessica")
        self.assertEqual(data["selected"], "jessica")
        self.assertEqual(data["people"][0]["status"], "not_configured")
        self.assertEqual(int(self.sent[0].headers["At"]), 2600)
        await self.settings.execute("test", "jessica")
        self.assertEqual(len(self.sent), 1)
        data, message = await self.settings.execute("confirm", "jessica")
        self.assertIn("mais tarde", message)
        self.assertEqual(data["people"][0]["status"], "not_configured")
        self.clock[0] = 2601
        data, _ = await self.settings.execute("view", "jessica")
        self.assertTrue(data["people"][0]["can_confirm"])
        data, _ = await self.settings.execute("confirm", "jessica")
        self.assertEqual(data["people"][0]["status"], "confirmed")
        self.assertEqual(
            PeopleStore(self.store.directory).get("jessica")["notifications"]["status"],
            "confirmed",
        )
        self.assertNotIn("status", self.store.get("deivid")["notifications"])

    async def test_invalid_action_or_unknown_person_never_publish(self) -> None:
        """Given a personal notification panel,
        When the action or person is unknown,
        Then no notification is published.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L68-L72
        """
        for action, person in [
            ("delete", "deivid"),
            ("test", "unknown"),
            ("confirm", ""),
        ]:
            with self.assertRaises(PeopleError):
                await self.settings.execute(action, person)
        self.assertEqual(self.sent, [])

    async def test_click_during_voice_onboarding_does_not_schedule_a_second_test(
        self,
    ) -> None:
        """Given a personal notification panel,
        When the panel requests a test during voice onboarding,
        Then the existing scheduled test is reused.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L74-L78
        """
        self.store.update_notification_state(
            "deivid", lambda s, t: t.update(status="scheduling", scheduled_for=2600)
        )
        _, message = await self.settings.execute("test", "deivid")
        self.assertIn("Já estou preparando", message)
        self.assertEqual(self.sent, [])

    async def test_network_error_is_shown_without_claiming_test_is_scheduled(
        self,
    ) -> None:
        """Given a personal notification panel,
        When the network fails,
        Then the panel reports an error without claiming delivery was scheduled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L80-L87
        """
        self.notifications.publisher = NtfyTestPublisher(
            httpx.MockTransport(lambda r: httpx.Response(503))
        )
        data, message = await self.settings.execute("test", "deivid")
        self.assertEqual(data["people"][0]["status"], "not_configured")
        self.assertEqual(data["people"][0]["test_status"], "uncertain")
        self.assertIn("não consegui confirmar", message)
        self.assertNotIn("evento está salvo", message)
        self.assertFalse(data["people"][0]["can_confirm"])

    async def test_publisher_requires_valid_topic_id_and_scheduled_time(self) -> None:
        """Given a personal notification panel,
        When the topic, message ID or scheduled time is invalid,
        Then the publisher rejects the request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L89-L98
        """
        receipt = dict(id="abc-_42", topic="sample", time=2600)
        for override in (
            {"id": "bad/id"},
            {"topic": "other"},
            {"time": True},
            {"time": 2606},
        ):
            with self.subTest(override=override), self.assertRaises(DeliveryError):
                publisher = NtfyTestPublisher(
                    httpx.MockTransport(
                        lambda _: httpx.Response(200, json={**receipt, **override})
                    )
                )
                await publisher.schedule_test("sample", "test", "Test", 2600)
        publisher = NtfyTestPublisher(
            httpx.MockTransport(lambda _: httpx.Response(200, json=receipt))
        )
        accepted = await publisher.schedule_test("sample", "test", "Test", 2605)
        self.assertEqual((accepted.test_id, accepted.scheduled_for), ("abc-_42", 2600))

    async def test_cancelled_publish_is_uncertain_and_never_retried_automatically(
        self,
    ) -> None:
        """Given a personal notification panel,
        When a publication is cancelled in flight,
        Then the outcome remains uncertain and no automatic retry occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_ntfy_settings.py#L100-L109
        """
        publisher = AsyncMock()
        publisher.schedule_test.side_effect = asyncio.CancelledError
        service = NtfyOnboarding(self.store, publisher, lambda: self.clock[0])
        profile = self.store.get("deivid")
        with self.assertRaises(asyncio.CancelledError):
            await service.start(profile)
        self.assertEqual(self.store.notification_test("deivid")["status"], "uncertain")
        await service.start(profile)
        publisher.schedule_test.assert_awaited_once()
