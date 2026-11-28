"""Behavior tests for people migration."""

from tests.support.people import populate
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xupon.features.people.profiles import PeopleError, PeopleStore


class ProfileMigrationTests(unittest.TestCase):
    def test_legacy_registration_is_removed_topic_changes_once_and_context_survives(
        self,
    ) -> None:
        """Given a legacy household profile,
        When migration runs repeatedly,
        Then obsolete registration data is removed, the topic changes once and personal context survives.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_migration.py#L12-L27
        """
        for status in ("pending", "confirmed", "not_configured", "uncertain"):
            with (
                self.subTest(status=status),
                tempfile.TemporaryDirectory() as directory,
            ):
                path = Path(directory) / "deivid.md"
                old = dict(
                    version=1,
                    id="deivid",
                    name="Deivid",
                    speaker_ids=["Deivid-Souza"],
                    notifications=dict(
                        topic="xupondeivid",
                        status=status,
                        test_id="old-test",
                        scheduled_for=100,
                        confirmed_at=120,
                    ),
                )
                path.write_text(
                    "---\n"
                    + json.dumps(old)
                    + "\n---\n# Deivid\n\n## Contexto\nMeu contexto.\n"
                )
                with patch(
                    "xupon.features.people.profiles.secrets.randbelow", return_value=42
                ):
                    store = PeopleStore(directory)
                profile = store.get("deivid")
                self.assertEqual(
                    profile["notifications"], {"topic": "xupon-deivid-000042"}
                )
                self.assertEqual(profile["speaker_ids"], ["Deivid-Souza"])
                self.assertIn("Meu contexto.", store.context(profile))
                self.assertEqual(
                    PeopleStore(directory).get("deivid")["notifications"],
                    profile["notifications"],
                )
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(store.notification_test("deivid"), {})

    def test_intermediate_registration_state_cannot_be_written_to_markdown(
        self,
    ) -> None:
        """Given a legacy household profile,
        When a profile has intermediate registration state,
        Then saving excludes that state from its Markdown.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_people_migration.py#L29-L35
        """
        with tempfile.TemporaryDirectory() as directory:
            store = populate(PeopleStore(directory))
            for status in ("pending", "scheduling", "uncertain", "not_configured"):
                with self.assertRaises(PeopleError):
                    store.update_notifications(
                        "deivid", lambda s: s.update(status=status)
                    )
                self.assertNotIn("status", store.get("deivid")["notifications"])
