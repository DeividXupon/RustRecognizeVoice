import json
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from xupon.conversation.memory import ConversationMemory, from_config


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.addCleanup(self.memory.close)

    def test_first_question_starts_sixty_minutes_and_empty_text_never_starts_it(self):
        self.assertEqual(self.memory.remaining_seconds, 0)
        self.assertEqual(self.memory.session_id, "")
        for text in ("", "   ", None, 1):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.memory.begin(text)
        self.assertEqual(self.memory.records, [])
        token, history = self.memory.begin("  Qual é a capital?  ")
        self.assertEqual(history, [])
        self.assertEqual(self.memory.remaining_seconds, 3600)
        self.assertEqual(self.memory.expires_at, 4600)
        self.assertEqual(self.memory.records, [dict(id=token, question="Qual é a capital?", answer="")])

    def test_renewal_at_minute_57_expires_at_minute_77_and_never_shortens_existing_deadline(self):
        self.memory.begin("Primeira pergunta")
        session_id = self.memory.session_id
        self.clock[0] += 60
        self.memory.begin("Pergunta no minuto um")
        self.assertEqual(self.memory.expires_at, 1000 + 60 * 60)
        self.clock[0] = 1000 + 57 * 60
        self.memory.begin("Pergunta no minuto 57")
        self.assertEqual(self.memory.expires_at, 1000 + 77 * 60)
        self.assertEqual(self.memory.remaining_seconds, 20 * 60)
        self.assertEqual(self.memory.session_id, session_id)
        self.clock[0] = 1000 + 76 * 60
        self.memory.begin("Pergunta no minuto 76")
        self.assertEqual(self.memory.expires_at, 1000 + 96 * 60)

    def test_exact_expiration_starts_new_session_and_drops_old_tokens(self):
        old, _ = self.memory.begin("Antiga")
        self.memory.update(old, "Resposta antiga")
        session_id = self.memory.session_id
        self.clock[0] += 3600
        new, history = self.memory.begin("Nova")
        self.assertEqual(history, [])
        self.assertNotEqual(self.memory.session_id, session_id)
        self.assertNotEqual(old, new)
        self.assertEqual(self.memory.remaining_seconds, 3600)
        self.assertFalse(self.memory.update(old, "Resposta atrasada"))
        self.assertEqual(len(self.memory.records), 1)

    def test_answer_updates_and_reads_never_renew_and_expired_answer_cannot_resurrect_context(self):
        token, _ = self.memory.begin("Pergunta")
        deadline = self.memory.expires_at
        self.clock[0] += 3590
        self.assertTrue(self.memory.update(token, "Resposta"))
        self.assertEqual(self.memory.expires_at, deadline)
        self.assertEqual(self.memory.remaining_seconds, 10)
        self.clock[0] += 10
        self.assertFalse(self.memory.update(token, "Chegou tarde"))
        self.assertEqual(self.memory.records, [])
        self.assertEqual(self.memory.session_id, "")
        self.assertEqual(self.memory.remaining_seconds, 0)

    def test_all_turns_are_retained_and_current_question_is_not_duplicated_in_history(self):
        for number in range(12):
            token, history = self.memory.begin(f"Pergunta {number}")
            self.assertEqual(len(history), number * 2)
            self.memory.update(token, f"Resposta {number}")
        token, history = self.memory.begin("Mais uma")
        self.assertEqual(len(self.memory.records), 13)
        self.assertEqual(len(history), 24)
        self.assertEqual(history[0], dict(role="user", text="Pergunta 0"))
        self.assertEqual(history[-1], dict(role="model", text="Resposta 11"))
        self.assertNotIn("Mais uma", [row["text"] for row in history])

    def test_unanswered_question_remains_without_inventing_a_model_reply(self):
        self.memory.begin("Pergunta cuja resposta falhou")
        _, history = self.memory.begin("Tente novamente")
        self.assertEqual(history, [dict(role="user", text="Pergunta cuja resposta falhou")])

    def test_interrupted_reply_is_saved_as_passed_and_replaced_without_duplicate_turn(self):
        token, _ = self.memory.begin("Uma pergunta")
        self.memory.update(token, "Resposta parcial\n(Resposta interrompida.)")
        self.memory.update(token, "Resposta completa\n(Resposta interrompida.)")
        self.assertEqual(len(self.memory.records), 1)
        _, history = self.memory.begin("Outra pergunta")
        self.assertEqual(history[-1]["text"], "Resposta completa\n(Resposta interrompida.)")

    def test_invalid_clocks_and_durations_are_rejected(self):
        for seconds in (None, True, 0, -1, float("nan"), float("inf")):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                ConversationMemory(initial_seconds=seconds)
        for clock in (None, True, -1, float("nan"), float("inf")):
            memory = ConversationMemory(clock=lambda: clock)
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                memory.begin("Pergunta")

    def test_overflow_cannot_create_an_infinite_context(self):
        memory = ConversationMemory(clock=lambda: 1e308, initial_seconds=1e308)
        with self.assertRaises(ValueError):
            memory.begin("Pergunta")
        self.assertEqual(memory.session_id, "")
        self.assertEqual(memory.records, [])
        self.assertIsNone(memory.expires_at)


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

    def test_restart_restores_session_questions_answers_and_extended_deadline(self):
        original = self.memory()
        token, _ = original.begin("Como me chamo?")
        original.update(token, "Você é Alex.")
        self.clock[0] += 57 * 60
        original.begin("Pergunta ainda sem resposta")
        session_id, deadline = original.session_id, original.expires_at
        original.close()
        mode = stat.S_IMODE(self.path.stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.clock[0] += 60
        restored = self.memory()
        self.assertEqual(restored.session_id, session_id)
        self.assertEqual(restored.expires_at, deadline)
        self.assertEqual(restored.remaining_seconds, 19 * 60)
        _, history = restored.begin("Continuação depois de reiniciar")
        self.assertEqual(history, [dict(role="user", text="Como me chamo?"),
                                   dict(role="model", text="Você é Alex."),
                                   dict(role="user", text="Pergunta ainda sem resposta")])

    def test_expired_file_is_cleared_and_never_loaded_into_new_context(self):
        original = self.memory()
        original.begin("Pergunta antiga")
        original.close()
        self.clock[0] += 3600
        restored = self.memory()
        self.assertEqual(restored.records, [])
        self.assertEqual(restored.session_id, "")
        restored.close()
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved["records"], [])
        self.assertIsNone(saved["expires_at"])

    def test_corrupt_file_is_nonfatal_and_reported_without_its_contents(self):
        self.path.parent.mkdir()
        for value in ('segredo que não deve ser exibido', '[]', '{"version":true}',
                      '{"version":1,"session_id":"","records":[{}]}'):
            self.path.write_text(value)
            memory = self.memory()
            self.assertTrue(memory.issue)
            self.assertNotIn("segredo", memory.issue)
            token, history = memory.begin("Uma nova pergunta")
            self.assertEqual(history, [])
            memory.update(token, "Resposta")
            memory.close()
            self.assertEqual(json.loads(self.path.read_text())["records"][0]["answer"], "Resposta")

    def test_invalid_saved_timestamps_and_duplicate_tokens_are_not_restored(self):
        original = self.memory()
        original.begin("Pergunta")
        original.close()
        valid = json.loads(self.path.read_text())
        invalid = [{**valid, "expires_at": float("inf")},
                   {**valid, "started_at": True},
                   {**valid, "started_at": valid["expires_at"]},
                   {**valid, "records": valid["records"] * 2},
                   {**valid, "records": [{**valid["records"][0], "id": "outro"}]}]
        for value in invalid:
            with self.subTest(value=value):
                self.path.write_text(json.dumps(value))
                restored = self.memory()
                self.assertEqual(restored.records, [])
                self.assertTrue(restored.issue)

    def test_write_failure_preserves_memory_and_does_not_leak_exception(self):
        memory = self.memory()
        with patch.object(memory, "_write_snapshot", side_effect=OSError("segredo")):
            token, _ = memory.begin("Pergunta")
            memory.update(token, "Resposta")
            memory.close()
        self.assertTrue(memory.issue)
        self.assertNotIn("segredo", memory.issue)
        self.assertEqual(memory.records[-1]["answer"], "Resposta")

    def test_latest_snapshot_survives_changes_while_disk_write_is_in_flight(self):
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
        self.assertEqual([record["question"] for record in saved["records"]], ["Primeira", "Segunda"])
        self.assertEqual(saved["records"][0]["answer"], "Resposta final")
        self.assertFalse(memory.issue)

    def test_atomic_replace_leaves_prior_file_readable_when_write_fails(self):
        original = self.memory()
        original.begin("Original")
        original.close()
        prior = self.path.read_bytes()
        memory = self.memory()
        with patch("xupon.conversation.memory.os.replace", side_effect=OSError("Falha de disco")):
            memory.begin("Nova")
            memory.close()
        self.assertEqual(self.path.read_bytes(), prior)
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])
        self.assertTrue(memory.issue)

    def test_close_has_bounded_wait_and_latest_pending_snapshot_is_not_lost(self):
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
        self.assertEqual(json.loads(self.path.read_text())["records"][0]["answer"], "Final")
        self.assertFalse(memory.issue)

    def test_config_selects_path_and_independent_timers(self):
        memory = from_config(dict(conversation_file=str(self.path),
                                  conversation_initial_minutes=60,
                                  conversation_extension_minutes=20,
                                  followup_seconds=10), clock=lambda: self.clock[0])
        self.addCleanup(memory.close)
        memory.begin("Pergunta")
        self.assertEqual(memory.path, self.path)
        self.assertEqual(memory.remaining_seconds, 3600)
        self.clock[0] += 57 * 60
        memory.begin("Outra pergunta")
        self.assertEqual(memory.remaining_seconds, 1200)

    def test_config_rejects_invalid_paths_booleans_and_nonfinite_durations(self):
        for config in (None, {"conversation_file": " "}, {"conversation_file": False},
                       {"conversation_initial_minutes": True},
                       {"conversation_extension_minutes": 0},
                       {"conversation_initial_minutes": float("inf")},
                       {"conversation_extension_minutes": "20"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                from_config(config)


if __name__ == "__main__":
    unittest.main()
