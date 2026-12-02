"""Exercise relational storage and upgrades through public local feature entry points."""

import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx

from xupon.adapters.intent_routing.kilo.router import KiloIntentRouter
from xupon.conversation.memory import ConversationMemory
from xupon.conversation.routing.contracts import RouterUnavailable
from xupon.features.calendar.events import validate_arguments
from xupon.features.calendar.sqlite_store import CalendarStore
from xupon.features.dashboard import activity, household, settings
from xupon.features.people.profiles import PeopleStore
from xupon.features.people.records import Profile
from xupon.features.people.registration import save_registration
from xupon.features.people.sqlite_store import SQLitePeopleStore
from xupon.storage import telemetry
from xupon.storage.database import Database, activate
from xupon.storage.lifecycle import begin_run, collect_expired, notify
from xupon.storage.migration import initialize


class InstallationTests(unittest.TestCase):
    """Use a disposable directory for original files and the new database."""

    def setUp(self) -> None:
        """Create the same paths that a packaged worker reads."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "config").mkdir()
        self.db = Database(self.root)
        self.addCleanup(activate, None)

    def legacy_profile(self) -> Profile:
        """Supply a public synthetic profile with independent private internals."""
        profile: Profile = {
            "id": "tester",
            "name": "Fixture Person",
            "version": 2,
            "speaker_ids": ["voice_fixture"],
            "secret_verifier": {"salt": "fixture-salt", "digest": "fixture-digest"},
            "notifications": {"topic": "xupon-tester-123456", "status": "confirmed"},
            "readings": [{"text": "Fixture reading", "path": "speaker/read.wav"}],
        }
        store = PeopleStore(self.root / "data/people")
        store.write_profile(
            profile, "# Fixture Person\n\n## Context\nLikes synthetic tests.\n"
        )
        store.update_notification_state(
            "tester",
            lambda _, record: record.update(
                {
                    "status": "scheduled",
                    "test_id": "fixture-receipt",
                    "scheduled_for": 1_900_000_000,
                }
            ),
        )
        return profile

    def test_import_preserves_durable_data_and_ignores_old_logs(self) -> None:
        """Given a populated file-based installation,
        When an interrupted import is fixed and run twice,
        Then links, values and reminder state survive and old technical logs stay out of the database.

        Source: docs/engineering/storage.md#upgrade-an-installation
        """
        profile = self.legacy_profile()
        legacy = CalendarStore(
            self.root / "data/calendar/calendar.sqlite3", clock=lambda: 1_800_000_000
        )
        arguments = validate_arguments(
            {"acao": "criar", "data": "2032-01-20", "titulo": "Fixture appointment"}
        )
        event = legacy.apply_and_read(
            arguments, {"id": profile["id"], "name": profile["name"]}
        )["event_id"]
        with legacy.connect() as conn:
            conn.execute(
                "UPDATE calendar_reminders SET status='scheduled',topic=?",
                (profile["notifications"]["topic"],),
            )
            conn.commit()
        (self.root / "logs").mkdir()
        log = self.root / "logs/worker.log"
        log.write_text("Old technical output")
        (self.root / "config/providers.json").write_text('{"stt":"google"}')
        bad = self.root / "config/speakers.json"
        bad.write_text('{"speaker_ids":["?"]}')
        with self.assertRaises(ValueError):
            initialize(self.db)
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertIsNone(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='events'"
                ).fetchone()
            )
        bad.write_text('{"enabled":true,"speaker_ids":["voice_fixture"]}')
        initialize(self.db)
        initialize(self.db)
        activate(self.db)
        with self.db.connect(readonly=True) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                tuple(conn.execute("SELECT id,person_id FROM events").fetchone()),
                (event, "tester"),
            )
            self.assertGreater(
                conn.execute("SELECT count(*) FROM calendar_reminders").fetchone()[0], 0
            )
            self.assertEqual(
                tuple(
                    conn.execute(
                        "SELECT event_id,event_key,status FROM calendar_reminders LIMIT 1"
                    ).fetchone()
                ),
                (event, event, "scheduled"),
            )
            self.assertEqual(
                conn.execute("SELECT count(*) FROM runtime_logs").fetchone()[0], 0
            )
        self.assertTrue(log.is_file())
        store = SQLitePeopleStore(self.db)
        self.assertEqual(
            store.notification_test("tester")["test_id"], "fixture-receipt"
        )
        self.assertEqual(store.get("tester"), profile)
        panel = json.dumps(household.people(self.db, {}))
        for private in (
            "fixture-salt",
            "fixture-digest",
            "xupon-tester-123456",
            "speaker/read.wav",
        ):
            self.assertNotIn(private, panel)
        self.assertIn("Likes synthetic tests.", panel)

        result = CalendarStore().apply_and_read(
            validate_arguments({"acao": "remover", "data": "2032-01-20", "id": event}),
            {"id": profile["id"], "name": profile["name"]},
        )
        self.assertEqual(result["status"], "deleted")
        with self.db.connect(readonly=True) as conn:
            job = conn.execute(
                "SELECT event_id,event_key,status,topic FROM calendar_reminders LIMIT 1"
            ).fetchone()
            self.assertEqual(
                tuple(job), (None, event, "cancel_pending", "xupon-tester-123456")
            )

    def test_service_details_keep_old_records_and_project_the_kilo_response(
        self,
    ) -> None:
        """Given a v3 installation with an older service error and a new Kilo 429,
        When the database upgrades and the dashboard reads the turn,
        Then it preserves the older record and shows the new response with credentials masked.

        Source: docs/engineering/storage.md#conversation-and-diagnostics
        """
        initialize(self.db)
        begin_run(self.db, "run", "run", "fixture", "streaming")
        with self.db.transaction() as conn:
            conn.execute("DROP TRIGGER discard_request_content")
            for table in ("request_events", "request_turns", "requests"):
                conn.execute(f"DROP TABLE {table}")
            conn.execute("DROP TABLE routing_trace")
            conn.execute("ALTER TABLE provider_calls DROP COLUMN diagnostics")
            conn.execute("PRAGMA user_version = 3")
            conn.execute(
                "INSERT INTO turn_metrics(id,run_id,worker_turn_id,started_at) VALUES ('run:2','run',2,1)"
            )
            conn.execute("""INSERT INTO provider_calls(id,run_id,turn_id,occurred_at,provider,capability,duration_ms,outcome,error_code)
                VALUES ('old','run','run:2',1,'kilo','routing',588,'error','RouterUnavailable')""")
        initialize(self.db)
        initialize(self.db)
        runtime = telemetry.Runtime(self.db, "run")
        telemetry.activate(runtime)
        self.addCleanup(runtime.close)
        self.addCleanup(telemetry.activate, None)

        async def call_router() -> None:
            router = KiloIntentRouter(
                "vendor/model:free",
                "pt-BR",
                httpx.MockTransport(
                    lambda _: httpx.Response(
                        429,
                        headers={"Retry-After": "17"},
                        json={
                            "error": {
                                "message": "Upstream rate limit; check provider request fixture-123",
                                "code": 429,
                                "metadata": {
                                    "raw": "Bearer synthetic-key: upstream temporarily unavailable",
                                    "limit_source": "upstream_provider_shared_pool",
                                },
                            }
                        },
                    )
                ),
            )
            try:
                with (
                    telemetry.in_turn(2),
                    patch(
                        "xupon.adapters.intent_routing.kilo.router.api_key",
                        return_value="synthetic-key",
                    ),
                    self.assertRaises(RouterUnavailable),
                ):
                    await router.classify(
                        "Private fixture prompt", ("conversation.answer",)
                    )
            finally:
                await router.aclose()

        asyncio.run(call_router())
        runtime.close()
        detail = activity.turn_details(self.db, "run:2")
        assert detail is not None and isinstance(detail["providers"], list)
        old, new = detail["providers"]
        self.assertEqual(old["error_code"], "RouterUnavailable")
        self.assertIsNone(old["diagnostics"])
        self.assertEqual(new["model"], "vendor/model:free")
        self.assertEqual(
            new["diagnostics"],
            {
                "operation": "classify",
                "response": {
                    "reason": "kilo.rate_limited",
                    "http_status": 429,
                    "provider_code": 429,
                    "retry_after_s": 17,
                    "body": {
                        "error": {
                            "code": 429,
                            "message": "Upstream rate limit; check provider request fixture-123",
                            "metadata": {
                                "raw": "Bearer [REDACTED]: upstream temporarily unavailable",
                                "limit_source": "upstream_provider_shared_pool",
                            },
                        }
                    },
                },
            },
        )
        for private in (
            "Private fixture prompt",
            "synthetic-key",
        ):
            self.assertNotIn(private, json.dumps(detail))

    def test_expiration_removes_private_context_and_keeps_turn_metrics(self) -> None:
        """Given a turn linked to a run, sources and an identity request,
        When the conversation expires and storage is swept,
        Then the panel loses access to private context and can still display timings.

        Source: docs/engineering/storage.md#conversation-and-diagnostics
        """
        initialize(self.db)
        begin_run(self.db, "run", "run", "fixture", "streaming")
        runtime = telemetry.Runtime(self.db, "run")
        telemetry.activate(runtime)
        self.addCleanup(runtime.close)
        self.addCleanup(telemetry.activate, None)
        now = [time.time()]
        memory = ConversationMemory(
            database=self.db, clock=lambda: now[0], initial_seconds=60
        )
        self.addCleanup(memory.close)
        token, _ = memory.begin("Fixture question", worker_turn=2)
        store = SQLitePeopleStore(self.db, clock=lambda: now[0])
        session = memory.session_id
        store.session(
            session, lambda state: state.update({"calendar_prompt": "Fixture prompt"})
        )
        memory.note_sources(
            token,
            [{"title": "Public source", "url": "https://example.org/evidence"}],
            "fixture-tool",
        )
        memory.update(token, "Fixture answer")
        telemetry.record_metrics(2, "done", {"reply_started": 400.0}, 260.0)
        memory.close()
        runtime.close()
        view = household.conversation(self.db, {})
        self.assertIn("Public source", json.dumps(view))
        self.assertEqual(store.session(session)["calendar_prompt"], "Fixture prompt")
        details = activity.turn_details(self.db, "run:2")
        self.assertIn("example.org", json.dumps(details))
        with self.db.transaction() as conn:
            conn.execute("UPDATE conversation_sessions SET expires_at=started_at+.01")
            conn.execute(
                "UPDATE conversation_sessions SET started_at=started_at-10,expires_at=expires_at-10"
            )
        collect_expired(self.db)
        with self.db.connect(readonly=True) as conn:
            for table in (
                "conversation_sessions",
                "conversation_turns",
                "pending_identity_requests",
                "web_search_sources",
            ):
                self.assertEqual(
                    conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0
                )
            self.assertEqual(
                conn.execute("SELECT response_latency_ms FROM turn_metrics").fetchone()[
                    0
                ],
                260.0,
            )

    def test_revision_fences_acknowledgements_and_rolls_back_invalid_edits(
        self,
    ) -> None:
        """Given an existing run and a saved settings revision,
        When settings change again and an older run becomes ready,
        Then only its loaded revision is applied and invalid edits do not leak into storage.

        Source: docs/engineering/storage.md#settings
        """
        initialize(self.db)
        activate(self.db)
        first = settings.save({"stt": "google", "research_enabled": "true"}, str)
        begin_run(self.db, "first", "first", "fixture", "legacy")
        second = settings.save({"units": "imperial"}, str)
        notify(self.db, "first", "ready")
        with self.assertRaises(ValueError):
            settings.save({"units": "metric", "search_engines": "ddgs,ddgs"}, str)
        with self.db.connect(readonly=True) as conn:
            states = dict(conn.execute("SELECT id,state FROM settings_revisions"))
            self.assertEqual(states, {first: "applied", second: "pending"})
            self.assertEqual(
                conn.execute("SELECT value FROM settings WHERE key='units'").fetchone()[
                    0
                ],
                '"imperial"',
            )
        begin_run(self.db, "second", "first", "fixture", "legacy")
        notify(self.db, "second", "failed")
        rows = activity.activity(self.db, {"kind": "run", "limit": "1"})
        self.assertIsNotNone(rows["next_cursor"])
        page = activity.activity(
            self.db, {"kind": "run", "limit": "1", "cursor": str(rows["next_cursor"])}
        )
        self.assertNotEqual(rows["items"], page["items"])

    def test_dashboard_saves_kilo_writer_and_private_key(self) -> None:
        """Given an existing installation,
        When the dashboard switches to Kilo Gateway and saves or clears its optional key,
        Then the worker sees the selected writer and model and only key status is public.

        Source: docs/guides/providers.md#connect-kilo-gateway
        """
        from xupon.adapters.llm.kilo.text import api_key
        from xupon.bootstrap.providers import ProviderSettings

        initialize(self.db)
        activate(self.db)
        key = "fixture-kilo-key"
        key_path = self.root / "data/dashboard/kilo/api-key"
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("xupon.storage.configuration.KILO_API_KEY_FILE", key_path),
        ):
            settings.save(
                {"llm": "kilo", "kilo_model": "vendor/model:free", "kilo_api_key": key},
                str,
            )
            config = ProviderSettings.load()
            self.assertEqual(
                (config.llm, config.kilo_model), ("kilo", "vendor/model:free")
            )
            shown = settings.settings(str, google_configured=False)
            self.assertTrue(shown["kilo_key_configured"])
            self.assertNotIn(key, json.dumps(shown))
            self.assertEqual(key_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(api_key(), key)
            with patch.dict("os.environ", {"KILO_API_KEY": "fixture-environment-key"}):
                self.assertIn("kilo_api_key", settings.locked_fields())
                self.assertEqual(api_key(), "fixture-environment-key")
                with self.assertRaisesRegex(ValueError, "locked"):
                    settings.save({"kilo_api_key": ""}, str)
            with self.assertRaisesRegex(ValueError, "invalid_settings"):
                settings.save({"kilo_model": "invalid model", "kilo_api_key": ""}, str)
            self.assertTrue(key_path.is_file())
            settings.save({"kilo_api_key": ""}, str)
            self.assertFalse(
                settings.settings(str, google_configured=False)["kilo_key_configured"]
            )
            self.assertFalse(key_path.exists())
            self.assertEqual(api_key(), "")

    def test_enrollment_keeps_only_committed_recordings(self) -> None:
        """Given an installation without a people directory,
        When a registration write fails and is retried,
        Then the accepted WAVs belong to the single committed profile.

        Source: docs/engineering/storage.md#database
        """
        initialize(self.db)
        store = SQLitePeopleStore(self.db)
        transaction = self.db.transaction

        @contextmanager
        def failing():
            """Simulate a failure before SQLite can commit the registration."""
            with transaction() as conn:
                yield conn
                raise OSError("Synthetic storage failure")

        samples = [bytes(160)] * 3
        with patch.object(self.db, "transaction", failing), self.assertRaises(OSError):
            save_registration(
                store,
                "Fixture Owner",
                "Wants test evidence",
                samples,
                "synthetic words",
            )
        self.assertEqual(list(store.directory.iterdir()), [])
        self.assertEqual(store.profiles(), [])
        save_registration(
            store, "Fixture Owner", "Wants test evidence", samples, "synthetic words"
        )
        saved = store.profiles()
        self.assertEqual(len(saved), 1)
        self.assertEqual(len(saved[0]["readings"]), 3)
        for recording in saved[0]["readings"]:
            self.assertTrue((store.directory / recording["path"]).is_file())

    def test_cross_run_and_orphan_references_are_rejected(self) -> None:
        """Given a live installation with foreign keys enabled,
        When a log references a turn from another run or an absent profile,
        Then SQLite rolls back the invalid write.

        Source: docs/engineering/storage.md#database
        """
        initialize(self.db)
        begin_run(self.db, "run", "run", "fixture", "legacy")
        begin_run(self.db, "run2", "run", "fixture", "streaming")
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO turn_metrics(id,run_id,worker_turn_id,started_at) VALUES('turn','run',1,1)"
            )
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO runtime_logs VALUES('log','run2','turn',1,'worker','info','test','test')"
            )
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO enrollment_recordings VALUES('absent',1,'text','recording.wav')"
            )
