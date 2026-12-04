"""Verify installation-local personality editing, activation and reply writer instructions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from xupon.adapters.llm.gemini.answers import GoogleAnswers
from xupon.adapters.llm.gemini.text import GeminiTextWriter
from xupon.adapters.llm.kilo.text import KiloTextWriter
from xupon.adapters.llm.claude.text import ClaudeTextWriter
from xupon.adapters.llm.openai.text import OpenAITextWriter
from xupon.bootstrap.regional import regional
from xupon.features.dashboard import personalities
from xupon.storage import configuration
from xupon.storage.database import Database, activate
from xupon.storage.migration import initialize


class PersonalityTests(unittest.TestCase):
    """Exercise the same settings transactions the dashboard and worker use."""

    def setUp(self) -> None:
        """Select a disposable Portuguese household independently of the host preferences."""
        self.enterContext(
            patch.dict("os.environ", {"XUPON_SPEECH_LANGUAGE": "pt-BR"}, clear=True)
        )
        self.db = Database(Path(self.enterContext(TemporaryDirectory())))
        initialize(self.db)
        activate(self.db)
        regional.cache_clear()
        self.addCleanup(regional.cache_clear)
        self.addCleanup(activate, None)
        self.addCleanup(configuration.unpin)

    def test_only_the_active_local_profile_reaches_writers(
        self,
    ) -> None:
        """Given a fresh household with the standard style and no saved profiles,
        When it creates, activates, switches, edits and clears profiles across worker restarts,
        Then each writer uses the active text, limits voice directions to spoken replies and keeps drafts inactive.

        Source: docs/reference/configuration.md#personality-profiles
        """
        neutral = GoogleAnswers("test-project").instruction
        initial = personalities.read(self.db)
        self.assertEqual(initial["active_id"], "")
        self.assertEqual(initial["profiles"], [])
        self.assertEqual(initial["default_id"], "builtin:pt-BR")
        default = next(
            item for item in initial["defaults"] if item["id"] == initial["default_id"]
        )
        self.assertIn(default["text"], neutral)
        self.assertIn(default["voice"], neutral)
        self.assertNotIn(
            default["voice"], KiloTextWriter(voice_enabled=False).instruction
        )
        self.assertIn("tom calmo e cordial", neutral)

        local = {
            "action": "save",
            "id": "",
            "name": "Sala",
            "text": "Responda com exemplos de música.",
            "voice": "Fale devagar.",
        }
        first = personalities.change(self.db, local)

        def select(ident: str) -> dict[str, object]:
            """Apply a selection through the dashboard operation."""
            return personalities.change(self.db, {"action": "activate", "id": ident})

        draft = {
            "action": "save",
            "id": "",
            "name": "Oficina",
            "text": "Frase {literal}.\nSegunda linha.",
            "voice": "Fale em tom baixo.",
        }
        saved = personalities.change(self.db, draft)
        self.assertEqual(saved["active_id"], "")
        self.assertIsNone(saved["revision"])
        self.assertEqual(GeminiTextWriter("test-project").instruction, neutral)
        self.assertIsNotNone(select(first["id"])["revision"])
        configuration.pin(self.db)
        for writer in (
            GoogleAnswers("test-project"),
            GeminiTextWriter("test-project"),
            KiloTextWriter(),
        ):
            self.assertIn(local["text"], writer.instruction)
            self.assertIn(local["voice"], writer.instruction)
            self.assertNotIn("tom calmo e cordial", writer.instruction)
        self.assertNotIn(
            local["voice"], GoogleAnswers("test-project", False).instruction
        )

        self.assertIsNotNone(select(saved["id"])["revision"])
        self.assertIn(local["text"], KiloTextWriter().instruction)
        configuration.pin(self.db)
        self.assertIsNone(select(saved["id"])["revision"])
        for writer in (
            GoogleAnswers("test-project", False),
            GeminiTextWriter("test-project", voice_enabled=False),
            KiloTextWriter(voice_enabled=False),
            ClaudeTextWriter(voice_enabled=False),
            OpenAITextWriter(voice_enabled=False),
        ):
            self.assertIn(draft["text"], writer.instruction)
            self.assertNotIn(draft["voice"], writer.instruction)
            self.assertNotIn(local["text"], writer.instruction)
        replacement = {**draft, "id": saved["id"], "text": "Texto revisado."}
        self.assertIsNotNone(personalities.change(self.db, replacement)["revision"])
        configuration.pin(self.db)
        self.assertIn(replacement["text"], KiloTextWriter().instruction)
        for writer in (KiloTextWriter(), ClaudeTextWriter(), OpenAITextWriter()):
            self.assertIn(draft["voice"], writer.instruction)
        self.assertIsNotNone(select("")["revision"])
        initialize(self.db)
        configuration.pin(self.db)
        self.assertEqual(KiloTextWriter().instruction, neutral)
        restored = personalities.read(self.db)
        self.assertEqual(restored["active_id"], "")
        self.assertEqual([p["name"] for p in restored["profiles"]], ["Sala", "Oficina"])

    def test_factory_profile_selection_preserves_speech_language(self) -> None:
        """Given a Portuguese household with both factory profiles available,
        When the English factory profile is chosen and a worker loads the update,
        Then the English instructions are used, speech stays in Portuguese and factory instructions stay read-only.

        Source: docs/reference/configuration.md#personality-profiles
        """
        chosen = personalities.change(
            self.db, {"action": "activate", "id": "builtin:en"}
        )
        self.assertIsNotNone(chosen["revision"])
        self.assertEqual(chosen["active_id"], "builtin:en")
        configuration.pin(self.db)
        english = KiloTextWriter().instruction
        self.assertIn("Keep a calm, warm tone", english)
        self.assertIn("Write to be heard", english)
        self.assertIn("Responda em pt-BR", english)
        with self.assertRaisesRegex(ValueError, "personality_read_only"):
            personalities.change(
                self.db,
                {
                    "action": "save",
                    "id": "builtin:en",
                    "name": "Test",
                    "text": "",
                    "voice": "",
                },
            )
        self.assertEqual(personalities.read(self.db)["defaults"], chosen["defaults"])

    def test_invalid_edits_leave_the_saved_selection_and_library_intact(self) -> None:
        """Given a local profile selected in the dashboard,
        When a browser sends an unknown ID, duplicate name, oversized text or invalid field,
        Then each operation fails without changing any profile or scheduling a new revision.

        Source: docs/reference/configuration.md#personality-profiles
        """
        entry = {"action": "save", "id": "", "name": "Fixture", "text": "", "voice": ""}
        saved = personalities.change(self.db, entry)
        personalities.change(self.db, {"action": "activate", "id": saved["id"]})
        original = personalities.read(self.db)
        history = configuration.revision_status(self.db)
        for invalid in (
            {"action": "activate", "id": "unknown"},
            {**entry, "name": "fixture"},
            {**entry, "text": "a" * 8001},
            {**entry, "voice": []},
            {**entry, "id": "missing"},
        ):
            with self.subTest(fields=invalid.keys()), self.assertRaises(ValueError):
                personalities.change(self.db, invalid)
        self.assertEqual(original, personalities.read(self.db))
        self.assertEqual(history, configuration.revision_status(self.db))

    def test_first_import_preserves_a_file_based_personality(self) -> None:
        """Given an installation with a local personality file and an active custom profile,
        When the worker starts and the dashboard subsequently clears the selection,
        Then the imported text stays editable and a restart keeps the saved selection empty.

        Source: docs/reference/configuration.md#personality-profiles
        """
        database = Database(Path(self.enterContext(TemporaryDirectory())))
        config = database.root / "config"
        config.mkdir()
        entry = {"name": "Fixture", "text": "Use {literal} wording.", "voice": ""}
        (config / "personality.json").write_text(
            json.dumps({"active_id": "local", "profiles": {"local": entry}})
        )
        initialize(database)
        activate(database)
        self.assertIn(
            entry["text"], GeminiTextWriter("test-project", False).instruction
        )
        initial = personalities.read(database)
        self.assertIn({"id": "local", **entry}, initial["profiles"])
        personalities.change(database, {"action": "activate", "id": ""})
        initialize(database)
        self.assertEqual(personalities.read(database)["active_id"], "")
        self.assertNotIn(entry["text"], KiloTextWriter().instruction)

    def test_legacy_selection_uses_local_overrides_or_the_default_style(self) -> None:
        """Given a selection that referred to a previously bundled profile,
        When the installation opens with and without its saved overrides,
        Then available private wording is used and a missing profile falls back to the standard style.

        Source: docs/reference/configuration.md#personality-profiles
        """
        with self.db.transaction() as conn:
            configuration.update(conn, self.db, {"personality": {"active_id": "xupon"}})
        fallback = personalities.read(self.db)
        self.assertEqual(fallback["active_id"], "")
        self.assertEqual(fallback["profiles"], [])
        self.assertIn("tom calmo e cordial", KiloTextWriter().instruction)

        override = {"name": "Teatro", "text": "Use o estilo da instalação."}
        with self.db.transaction() as conn:
            configuration.update(
                conn, self.db, {"personality": {"profiles": {"xupon": override}}}
            )
        restored = personalities.read(self.db)
        self.assertEqual(restored["active_id"], "xupon")
        self.assertEqual(
            restored["profiles"], [{"id": "xupon", **override, "voice": ""}]
        )
        self.assertIn(override["text"], KiloTextWriter().instruction)
        self.assertIsNone(
            personalities.change(
                self.db, {"action": "save", "id": "xupon", **override, "voice": ""}
            )["revision"]
        )
