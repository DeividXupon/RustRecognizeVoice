"""Behavior tests for conversation memory."""

import json
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from xupon.conversation.memory import ConversationMemory, from_config


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "context" / "conversation.json"
        self.clock = [1000.0]

    def memory(self):
        value = ConversationMemory(self.path, clock=lambda: self.clock[0])
        self.addCleanup(value.close)
        return value

    def test_restart_restores_session_questions_answers_and_extended_deadline(
        self,
    ) -> None:
        """Given a household with persisted conversation memory,
        When the worker restarts before expiry,
        Then the session, turn text and extended deadline are restored.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L128-L146
        """
        original = self.memory()
        token, _ = original.begin("Como me chamo?")
        original.update(token, "Você é Alex.")
        self.clock[0] += 14 * 60
        original.begin("Pergunta ainda sem resposta")
        session_id, deadline = original.session_id, original.expires_at
        original.close()
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.clock[0] += 60
        restored = self.memory()
        self.assertEqual(restored.session_id, session_id)
        self.assertEqual(restored.expires_at, deadline)
        self.assertEqual(restored.remaining_seconds, 14 * 60)
        _, history = restored.begin("Continuação depois de reiniciar")
        self.assertEqual(
            history,
            [
                dict(role="user", text="Como me chamo?"),
                dict(role="model", text="Você é Alex."),
                dict(role="user", text="Pergunta ainda sem resposta"),
            ],
        )

    def test_expired_file_is_cleared_and_never_loaded_into_new_context(self) -> None:
        """Given a household with persisted conversation memory,
        When the saved session has expired,
        Then old history is cleared before a new conversation starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L148-L159
        """
        original = self.memory()
        original.begin("Pergunta antiga")
        original.close()
        self.clock[0] += 15 * 60
        restored = self.memory()
        self.assertEqual(restored.records, [])
        self.assertEqual(restored.session_id, "")
        restored.close()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["records"], [])
        self.assertIsNone(saved["expires_at"])

    def test_corrupt_file_is_nonfatal_and_reported_without_its_contents(self) -> None:
        """Given a household with persisted conversation memory,
        When the saved file is corrupt,
        Then startup continues with a diagnostic that omits its contents.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L161-L173
        """
        self.path.parent.mkdir()
        for value in (
            "segredo que não deve ser exibido",
            "[]",
            '{"version":true}',
            '{"version":1,"session_id":"","records":[{}]}',
        ):
            self.path.write_text(value)
            memory = self.memory()
            self.assertTrue(memory.issue)
            self.assertNotIn("segredo", memory.issue)
            token, history = memory.begin("Uma nova pergunta")
            self.assertEqual(history, [])
            memory.update(token, "Resposta")
            memory.close()
            self.assertEqual(
                json.loads(self.path.read_text())["records"][0]["answer"], "Resposta"
            )

    def test_invalid_saved_timestamps_and_duplicate_tokens_are_not_restored(
        self,
    ) -> None:
        """Given a household with persisted conversation memory,
        When saved timestamps or tokens violate the contract,
        Then the invalid snapshot is not restored.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L175-L190
        """
        original = self.memory()
        original.begin("Pergunta")
        original.close()
        valid = json.loads(self.path.read_text())
        invalid = [
            {**valid, "expires_at": float("inf")},
            {**valid, "started_at": True},
            {**valid, "started_at": valid["expires_at"]},
            {**valid, "records": valid["records"] * 2},
            {**valid, "records": [{**valid["records"][0], "id": "outro"}]},
        ]
        for value in invalid:
            with self.subTest(value=value):
                self.path.write_text(json.dumps(value))
                restored = self.memory()
                self.assertEqual(restored.records, [])
                self.assertTrue(restored.issue)

    def test_write_failure_preserves_memory_and_does_not_leak_exception(self) -> None:
        """Given a household with persisted conversation memory,
        When disk writes fail,
        Then in-memory history remains usable and private error details stay hidden.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L192-L200
        """
        memory = self.memory()
        with patch.object(memory, "_write_snapshot", side_effect=OSError("segredo")):
            token, _ = memory.begin("Pergunta")
            memory.update(token, "Resposta")
            memory.close()
        self.assertTrue(memory.issue)
        self.assertNotIn("segredo", memory.issue)
        self.assertEqual(memory.records[-1]["answer"], "Resposta")

    def test_latest_snapshot_survives_changes_while_disk_write_is_in_flight(
        self,
    ) -> None:
        """Given a household with persisted conversation memory,
        When history changes during a write,
        Then the latest state reaches disk.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L202-L220
        """
        memory = self.memory()
        entered, release = threading.Event(), threading.Event()
        write = memory._write_snapshot

        def slow(snapshot):
            entered.set()
            release.wait(2)
            write(snapshot)

        with patch.object(memory, "_write_snapshot", side_effect=slow):
            token, _ = memory.begin("Primeira")
            self.assertTrue(entered.wait(1))
            memory.update(token, "Resposta final")
            memory.begin("Segunda")
            release.set()
            memory.close()
        saved = json.loads(self.path.read_text())
        self.assertEqual(
            [record["question"] for record in saved["records"]], ["Primeira", "Segunda"]
        )
        self.assertEqual(saved["records"][0]["answer"], "Resposta final")
        self.assertFalse(memory.issue)

    def test_atomic_replace_leaves_prior_file_readable_when_write_fails(self) -> None:
        """Given a household with persisted conversation memory,
        When atomic replacement fails,
        Then the prior snapshot remains readable.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L222-L233
        """
        original = self.memory()
        original.begin("Original")
        original.close()
        prior = self.path.read_bytes()
        memory = self.memory()
        with patch(
            "xupon.conversation.memory.os.replace",
            side_effect=OSError("Falha de disco"),
        ):
            memory.begin("Nova")
            memory.close()
        self.assertEqual(self.path.read_bytes(), prior)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        self.assertTrue(memory.issue)

    def test_close_has_bounded_wait_and_latest_pending_snapshot_is_not_lost(
        self,
    ) -> None:
        """Given a household with persisted conversation memory,
        When shutdown starts with a write pending,
        Then the wait is bounded and the latest pending state is preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L235-L254
        """
        memory = self.memory()
        entered, release = threading.Event(), threading.Event()
        write = memory._write_snapshot

        def blocked(snapshot):
            entered.set()
            release.wait(3)
            write(snapshot)

        with patch.object(memory, "_write_snapshot", side_effect=blocked):
            token, _ = memory.begin("Primeira")
            self.assertTrue(entered.wait(1))
            memory.update(token, "Final")
            started = time.monotonic()
            memory.close()
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertTrue(memory.issue)
            release.set()
            memory.close()
        self.assertEqual(
            json.loads(self.path.read_text())["records"][0]["answer"], "Final"
        )
        self.assertFalse(memory.issue)

    def test_config_selects_path_and_independent_timers(self) -> None:
        """Given a household with persisted conversation memory,
        When the profile changes paths or timers,
        Then memory uses independently configured values.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L256-L267
        """
        memory = from_config(
            dict(
                conversation_file=str(self.path),
                conversation_initial_minutes=60,
                conversation_extension_minutes=20,
                followup_seconds=10,
            ),
            clock=lambda: self.clock[0],
        )
        self.addCleanup(memory.close)
        memory.begin("Pergunta")
        self.assertEqual(memory.path, self.path)
        self.assertEqual(memory.remaining_seconds, 3600)
        self.clock[0] += 60
        memory.begin("Ainda há tempo")
        self.assertEqual(memory.remaining_seconds, 59 * 60)
        self.clock[0] += 56 * 60
        memory.begin("Outra pergunta")
        self.assertEqual(memory.remaining_seconds, 1200)

    def test_config_rejects_invalid_paths_booleans_and_nonfinite_durations(
        self,
    ) -> None:
        """Given a household with persisted conversation memory,
        When a path, boolean or nonfinite duration is invalid,
        Then configuration fails before persistence starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_conversation_memory.py#L269-L276
        """
        for config in (
            None,
            {"conversation_file": " "},
            {"conversation_file": False},
            {"conversation_initial_minutes": True},
            {"conversation_extension_minutes": 0},
            {"conversation_initial_minutes": float("inf")},
            {"conversation_extension_minutes": "20"},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                from_config(config)
