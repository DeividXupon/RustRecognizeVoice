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

    def test_xupon_is_available_but_only_the_active_profile_reaches_writers(
        self,
    ) -> None:
        """Given a household with the original Xupon personality and no selection,
        When it creates, activates, switches, edits and clears profiles across worker restarts,
        Then each writer uses the active text, limits voice directions to spoken replies and keeps drafts inactive.

        Source: docs/reference/configuration.md#personality-profiles
        """
        neutral = GoogleAnswers("test-project").instruction
        initial = personalities.read(self.db)
        self.assertEqual(initial["active_id"], "")
        (xupon,) = initial["profiles"]
        self.assertEqual(xupon["name"], "Xupon")
        self.assertIn("maior mestre do mal", xupon["text"])
        self.assertIn("indignação fingida", xupon["voice"])
        self.assertNotIn("mestre do mal", neutral)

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
        self.assertIsNotNone(select("xupon")["revision"])
        configuration.pin(self.db)
        for writer in (
            GoogleAnswers("test-project"),
            GeminiTextWriter("test-project"),
            KiloTextWriter(),
        ):
            self.assertIn(xupon["text"], writer.instruction)
            self.assertIn(xupon["voice"], writer.instruction)
        self.assertNotIn(
            xupon["voice"], GoogleAnswers("test-project", False).instruction
        )

        self.assertIsNotNone(select(saved["id"])["revision"])
        self.assertIn(xupon["text"], KiloTextWriter().instruction)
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
            self.assertNotIn("mestre do mal", writer.instruction)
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
        self.assertEqual(
            [p["name"] for p in restored["profiles"]], ["Xupon", "Oficina"]
        )

    def test_invalid_edits_leave_the_saved_selection_and_library_intact(self) -> None:
        """Given the original profile selected in the dashboard,
        When a browser sends an unknown ID, duplicate name, oversized text or invalid field,
        Then each operation fails without changing any profile or scheduling a new revision.

        Source: docs/reference/configuration.md#personality-profiles
        """
        personalities.change(self.db, {"action": "activate", "id": "xupon"})
        original = personalities.read(self.db)
        history = configuration.revision_status(self.db)
        entry = {"action": "save", "id": "", "name": "Fixture", "text": "", "voice": ""}
        for invalid in (
            {"action": "activate", "id": "unknown"},
            {**entry, "name": "XUPON"},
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

    def test_renaming_xupon_preserves_its_localized_instructions(self) -> None:
        """Given the active bundled Xupon profile in Portuguese,
        When the household renames it and switches the speech language to English,
        Then the name persists, the wording follows the language, and renaming alone needs no restart.

        Source: docs/reference/configuration.md#personality-profiles
        """
        selected = personalities.change(self.db, {"action": "activate", "id": "xupon"})
        (original,) = selected["profiles"]
        edited = personalities.change(
            self.db, {**original, "action": "save", "name": "Teatro"}
        )
        self.assertIsNone(edited["revision"])
        with patch.dict("os.environ", {"XUPON_SPEECH_LANGUAGE": "en-US"}):
            (translated,) = personalities.read(self.db)["profiles"]
            self.assertEqual(translated["name"], "Teatro")
            self.assertIn("playful villain", translated["text"])
            self.assertIn("vocal directions", translated["voice"])
