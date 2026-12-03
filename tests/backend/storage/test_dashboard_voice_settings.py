"""Verify voice choices saved through the dashboard's configuration boundary."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xupon.bootstrap.providers import ProviderSettings
from xupon.features.dashboard import settings
from xupon.storage import configuration
from xupon.storage.database import Database, activate
from xupon.storage.migration import initialize


class DashboardVoiceSettingsTests(unittest.TestCase):
    """Use a private installation database with synthetic voice preferences."""

    def test_groq_speech_selection_and_backup_round_trip(self) -> None:
        """Given a household choosing Groq in the Services dashboard,
        When Groq is saved as a primary and then as a reserve,
        Then the worker loads the same order the dashboard displays.

        Source: docs/engineering/providers.md#groq-whisper-large-v3
        """
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {}, clear=True),
        ):
            db = Database(Path(directory))
            initialize(db)
            activate(db)
            self.addCleanup(activate, None)
            for primary, reserve in (("groq", "uncloseai"), ("uncloseai", "groq")):
                settings.save({"stt": primary, "stt_fallbacks": reserve}, str)
                values = settings.settings(str, False)["values"]
                self.assertEqual(
                    (values["stt"], values["stt_fallbacks"]), (primary, reserve)
                )
                loaded = ProviderSettings.load()
                self.assertEqual(loaded.chain("stt", loaded.stt), (primary, reserve))

    def test_switches_synthesizer_and_preserves_the_elevenlabs_voice(self) -> None:
        """Given a saved ElevenLabs model and voice ID,
        When the dashboard selects Piper and later switches back,
        Then the worker loads each synthesizer and the saved ElevenLabs voice survives.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = Database(Path(directory.name))
        self.addCleanup(activate, None)
        with patch.dict("os.environ", {}, clear=True):
            initialize(db)
            activate(db)
            settings.save({"tts_model": "eleven_v3", "voice_id": "FixtureVoice"}, str)
            self.assertIsNotNone(
                settings.save(
                    {"tts_provider": "piper", "piper_voice": "pt_BR-faber-medium"}, str
                )
            )
            self.assertEqual(ProviderSettings.load().tts, "piper")
            payload = settings.settings(str, google_configured=False)
            self.assertEqual(payload["tts_provider"], "piper")
            self.assertEqual(payload["values"]["piper_voice"], "pt_BR-faber-medium")
            with self.assertRaisesRegex(settings.InputError, "invalid_settings"):
                settings.save({"piper_voice": "../untrusted.onnx"}, str)
            with patch.dict(
                "os.environ", {"XUPON_PIPER_MODEL": "/private/fixture.onnx"}
            ):
                override = settings.settings(str, google_configured=False)
                self.assertEqual(override["values"]["piper_voice"], "fixture")
                self.assertIn("piper_voice", override["locked"])
                with self.assertRaisesRegex(settings.InputError, "locked"):
                    settings.save({"piper_voice": "pt_BR-cadu-medium"}, str)
            settings.save({"tts_provider": "elevenlabs", "tts_model": "eleven_v4"}, str)
            self.assertEqual(ProviderSettings.load().tts, "elevenlabs")
            voice = configuration.profile("tts")
            assert voice is not None
            self.assertEqual(
                (voice["model"], voice["voice_id"]), ("eleven_v4", "FixtureVoice")
            )
            self.assertEqual(voice["piper_voice"], "pt_BR-faber-medium")
            with self.assertRaisesRegex(settings.InputError, "invalid_settings"):
                settings.save({"tts_provider": "unknown"}, str)
            with patch.dict("os.environ", {"XUPON_TTS_PROVIDER": "piper"}):
                payload = settings.settings(str, google_configured=False)
                self.assertEqual(payload["tts_provider"], "piper")
                locked = payload["locked"]
                assert isinstance(locked, list)
                self.assertIn("tts_provider", locked)
                with self.assertRaisesRegex(settings.InputError, "locked"):
                    settings.save({"tts_provider": "elevenlabs"}, str)

    def test_persists_ordered_reserves_atomically(self) -> None:
        """Given an installation without backup providers,
        When the dashboard saves, clears or submits an invalid cascade,
        Then the worker uses only the last valid order and other fields remain intact.

        Source: docs/engineering/providers.md#provider-cascades
        """
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict("os.environ", {}, clear=True),
        ):
            db = Database(Path(directory))
            initialize(db)
            activate(db)
            self.addCleanup(activate, None)
            self.assertEqual(ProviderSettings.load().chain("tts", "piper"), ("piper",))
            settings.save(
                {"stt_fallbacks": "google,uncloseai", "tts_fallbacks": "piper"}, str
            )
            self.assertEqual(
                settings.settings(str, False)["values"]["stt_fallbacks"],
                "google,uncloseai",
            )
            self.assertEqual(
                ProviderSettings.load().chain("stt", "elevenlabs"),
                ("elevenlabs", "google", "uncloseai"),
            )
            for invalid in ("piper", "google,google", ["google"], "google,"):
                with self.assertRaises(settings.InputError):
                    settings.save({"tts_fallbacks": "", "stt_fallbacks": invalid}, str)
                self.assertEqual(
                    ProviderSettings.load().chain("tts", "elevenlabs"),
                    ("elevenlabs", "piper"),
                )
            settings.save({"stt_fallbacks": ""}, str)
            self.assertEqual(
                ProviderSettings.load().chain("stt", "google"), ("google",)
            )
