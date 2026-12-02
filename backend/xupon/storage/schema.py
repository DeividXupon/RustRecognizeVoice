"""Define the installation's versioned relational data model."""

VERSION = 6

HOUSEHOLD = (
    """CREATE TABLE imports (
        name TEXT PRIMARY KEY, imported_at REAL NOT NULL
    )""",
    """CREATE TABLE settings (
        scope TEXT NOT NULL, section TEXT NOT NULL, key TEXT NOT NULL,
        value TEXT NOT NULL,
        PRIMARY KEY (scope, section, key)
    ) WITHOUT ROWID""",
    """CREATE TABLE settings_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        saved_at REAL NOT NULL, origin TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('pending','applying','applied','failed','superseded')),
        completed_at REAL
    )""",
    """CREATE TABLE settings_changes (
        revision_id INTEGER NOT NULL REFERENCES settings_revisions(id) ON DELETE CASCADE,
        section TEXT NOT NULL, key TEXT NOT NULL,
        PRIMARY KEY (revision_id, section, key)
    ) WITHOUT ROWID""",
    """CREATE TABLE people (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL, secret_verifier TEXT
    )""",
    """CREATE TABLE speaker_identities (
        provider TEXT NOT NULL, speaker_id TEXT NOT NULL,
        person_id TEXT REFERENCES people(id) ON DELETE SET NULL,
        enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
        PRIMARY KEY (provider, speaker_id)
    ) WITHOUT ROWID""",
    """CREATE INDEX speaker_person ON speaker_identities(person_id)""",
    """CREATE TABLE enrollment_recordings (
        person_id TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK (position > 0),
        text TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        PRIMARY KEY (person_id, position)
    ) WITHOUT ROWID""",
    """CREATE TABLE notification_subscriptions (
        person_id TEXT PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
        topic TEXT NOT NULL UNIQUE, status TEXT, confirmed_at INTEGER, confirmation_source TEXT
    )""",
    """CREATE TABLE notification_tests (
        test_id TEXT PRIMARY KEY,
        person_id TEXT NOT NULL UNIQUE REFERENCES notification_subscriptions(person_id) ON DELETE CASCADE,
        topic TEXT NOT NULL, status TEXT, scheduled_for INTEGER, receipt_id TEXT NOT NULL
    )""",
    """CREATE TABLE events (
        id TEXT PRIMARY KEY, date TEXT NOT NULL, time TEXT NOT NULL,
        title TEXT NOT NULL, description TEXT NOT NULL, timezone TEXT NOT NULL,
        created_at TEXT NOT NULL, author_id TEXT NOT NULL DEFAULT '',
        author_name TEXT NOT NULL DEFAULT '',
        person_id TEXT REFERENCES people(id) ON DELETE SET NULL,
        UNIQUE(date, time, title, description)
    )""",
    """CREATE INDEX events_person ON events(person_id)""",
    """CREATE TABLE calendar_reminders (
        sequence TEXT PRIMARY KEY,
        event_id TEXT REFERENCES events(id) ON DELETE SET NULL,
        event_key TEXT NOT NULL, author_id TEXT NOT NULL,
        person_id TEXT REFERENCES people(id) ON DELETE SET NULL,
        title TEXT NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL,
        slot TEXT NOT NULL, due_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', topic TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
        UNIQUE(event_key, slot)
    )""",
    """CREATE INDEX reminders_due ON calendar_reminders(status, due_at)""",
    """CREATE INDEX reminders_event ON calendar_reminders(event_id)""",
    """CREATE INDEX reminders_person ON calendar_reminders(person_id)""",
    """CREATE TABLE holidays (
        source TEXT NOT NULL, region TEXT NOT NULL, year INTEGER NOT NULL,
        fetched_at REAL NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (source, region, year)
    ) WITHOUT ROWID""",
)

ACTIVITY = (
    """CREATE TABLE assistant_runs (
        id TEXT PRIMARY KEY, launch_id TEXT NOT NULL, version TEXT NOT NULL, mode TEXT NOT NULL,
        started_at REAL NOT NULL, heartbeat_at REAL NOT NULL, finished_at REAL,
        outcome TEXT NOT NULL DEFAULT 'starting',
        revision_id INTEGER REFERENCES settings_revisions(id) ON DELETE SET NULL
    )""",
    """CREATE INDEX runs_started ON assistant_runs(started_at)""",
    """CREATE TABLE turn_metrics (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES assistant_runs(id) ON DELETE CASCADE,
        worker_turn_id INTEGER NOT NULL, started_at REAL NOT NULL, finished_at REAL,
        trigger TEXT NOT NULL DEFAULT 'unknown', outcome TEXT NOT NULL DEFAULT 'pending',
        marks_ms TEXT NOT NULL DEFAULT '{}', response_latency_ms REAL,
        UNIQUE (run_id, worker_turn_id), UNIQUE (run_id, id)
    )""",
    """CREATE INDEX turns_started ON turn_metrics(started_at)""",
    """CREATE TABLE runtime_logs (
        id TEXT PRIMARY KEY, run_id TEXT REFERENCES assistant_runs(id) ON DELETE CASCADE,
        turn_id TEXT, occurred_at REAL NOT NULL, component TEXT NOT NULL,
        severity TEXT NOT NULL, code TEXT NOT NULL, message TEXT NOT NULL,
        CHECK (turn_id IS NULL OR run_id IS NOT NULL),
        FOREIGN KEY (run_id, turn_id) REFERENCES turn_metrics(run_id, id) ON DELETE CASCADE
    )""",
    """CREATE TABLE tool_executions (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES assistant_runs(id) ON DELETE CASCADE,
        turn_id TEXT, occurred_at REAL NOT NULL, tool TEXT NOT NULL, step INTEGER,
        duration_ms REAL NOT NULL, outcome TEXT NOT NULL, error_code TEXT,
        FOREIGN KEY (run_id, turn_id) REFERENCES turn_metrics(run_id,id) ON DELETE CASCADE
    )""",
    """CREATE TABLE provider_calls (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES assistant_runs(id) ON DELETE CASCADE,
        turn_id TEXT, tool_id TEXT REFERENCES tool_executions(id) ON DELETE SET NULL,
        occurred_at REAL NOT NULL, provider TEXT NOT NULL, capability TEXT NOT NULL, model TEXT,
        duration_ms REAL NOT NULL, outcome TEXT NOT NULL, error_code TEXT, usage TEXT,
        FOREIGN KEY (run_id, turn_id) REFERENCES turn_metrics(run_id,id) ON DELETE CASCADE
    )""",
    """CREATE TABLE wake_events (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES assistant_runs(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL UNIQUE, occurred_at REAL NOT NULL, detector TEXT NOT NULL,
        score REAL, threshold REAL, recognized INTEGER CHECK (recognized IN (0, 1)),
        FOREIGN KEY (run_id, turn_id) REFERENCES turn_metrics(run_id,id) ON DELETE CASCADE
    )""",
    """CREATE TABLE audio_device_events (
        id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES assistant_runs(id) ON DELETE CASCADE,
        occurred_at REAL NOT NULL, direction TEXT NOT NULL, device TEXT,
        state TEXT NOT NULL, downtime_ms REAL
    )""",
    """CREATE INDEX logs_recent ON runtime_logs(occurred_at, id)""",
    """CREATE INDEX tool_recent ON tool_executions(occurred_at, id)""",
    """CREATE INDEX provider_recent ON provider_calls(occurred_at, id)""",
    """CREATE INDEX wake_recent ON wake_events(occurred_at, id)""",
    """CREATE INDEX audio_recent ON audio_device_events(occurred_at, id)""",
    """CREATE INDEX logs_turn ON runtime_logs(run_id, turn_id)""",
    """CREATE INDEX tool_turn ON tool_executions(run_id, turn_id)""",
    """CREATE INDEX provider_turn ON provider_calls(run_id, turn_id)""",
    """CREATE INDEX provider_tool ON provider_calls(tool_id)""",
    """CREATE INDEX audio_run ON audio_device_events(run_id)""",
)

CONVERSATION = (
    """CREATE TABLE conversation_sessions (
        id TEXT PRIMARY KEY, started_at REAL NOT NULL, expires_at REAL NOT NULL,
        CHECK (started_at < expires_at)
    )""",
    """CREATE TABLE conversation_turns (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES conversation_sessions(id) ON DELETE CASCADE,
        position INTEGER NOT NULL, question TEXT NOT NULL, answer TEXT NOT NULL,
        interrupted INTEGER NOT NULL DEFAULT 0 CHECK (interrupted IN (0, 1)),
        metrics_id TEXT REFERENCES turn_metrics(id) ON DELETE SET NULL,
        UNIQUE(session_id, position)
    )""",
    """CREATE INDEX conversation_metrics ON conversation_turns(metrics_id)""",
    """CREATE TABLE pending_identity_requests (
        session_id TEXT PRIMARY KEY REFERENCES conversation_sessions(id) ON DELETE CASCADE,
        payload TEXT NOT NULL, expires_at REAL NOT NULL
    )""",
    """CREATE TABLE web_search_sources (
        turn_id TEXT NOT NULL REFERENCES conversation_turns(id) ON DELETE CASCADE,
        search_position INTEGER NOT NULL, position INTEGER NOT NULL,
        tool_id TEXT REFERENCES tool_executions(id) ON DELETE SET NULL,
        title TEXT NOT NULL, url TEXT NOT NULL,
        PRIMARY KEY (turn_id, search_position, position)
    ) WITHOUT ROWID""",
    """CREATE INDEX source_tool ON web_search_sources(tool_id)""",
)

SESSION_HISTORY = (
    """CREATE TABLE session_history (
        id TEXT PRIMARY KEY, started_at REAL NOT NULL, expires_at REAL NOT NULL,
        turn_count INTEGER NOT NULL DEFAULT 0 CHECK (turn_count >= 0),
        summary TEXT NOT NULL DEFAULT '' CHECK (length(summary) <= 1350),
        topic_notes TEXT NOT NULL DEFAULT '[]',
        CHECK (started_at < expires_at)
    ) WITHOUT ROWID""",
    """CREATE INDEX session_history_started ON session_history(started_at,id)""",
    """CREATE INDEX session_history_expiry ON session_history(expires_at)""",
)

ROUTING_TRACE = (
    """CREATE TABLE routing_trace (
        id INTEGER PRIMARY KEY,
        turn_id TEXT NOT NULL REFERENCES turn_metrics(id) ON DELETE CASCADE,
        occurred_at REAL NOT NULL, stage TEXT NOT NULL, routes TEXT NOT NULL, tool TEXT
    )""",
    """CREATE INDEX routing_trace_turn ON routing_trace(turn_id,id)""",
)

REQUESTS = (
    """CREATE TABLE requests (
        id TEXT PRIMARY KEY,
        session_id TEXT REFERENCES conversation_sessions(id) ON DELETE SET NULL,
        run_id TEXT REFERENCES assistant_runs(id) ON DELETE SET NULL,
        owner TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN (
            'received','contextualizing','understanding','deciding','executing','evaluating',
            'replanning','awaiting_user','completed','partially_completed','failed','cancelled'
        )),
        max_replans INTEGER NOT NULL CHECK (max_replans BETWEEN 0 AND 3),
        replan_count INTEGER NOT NULL DEFAULT 0 CHECK (replan_count BETWEEN 0 AND max_replans),
        started_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL,
        content_expires_at REAL
    )""",
    """CREATE INDEX requests_session ON requests(session_id,owner,status,updated_at)""",
    """CREATE INDEX requests_retention ON requests(finished_at)""",
    """CREATE INDEX requests_run ON requests(run_id,status)""",
    """CREATE TABLE request_turns (
        request_id TEXT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK (position >= 0),
        metrics_id TEXT UNIQUE REFERENCES turn_metrics(id) ON DELETE SET NULL,
        turn_key TEXT,
        PRIMARY KEY (request_id,position)
    ) WITHOUT ROWID""",
    """CREATE TABLE request_events (
        id INTEGER PRIMARY KEY,
        request_id TEXT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
        occurred_at REAL NOT NULL, iteration INTEGER NOT NULL CHECK (iteration BETWEEN 0 AND 4),
        stage TEXT NOT NULL, status TEXT NOT NULL, duration_ms REAL CHECK (duration_ms >= 0),
        decision TEXT, tool TEXT, outcome TEXT, retry_count INTEGER CHECK (retry_count >= 0),
        payload TEXT, effect_key TEXT
    )""",
    """CREATE INDEX request_events_sequence ON request_events(request_id,id)""",
    """CREATE UNIQUE INDEX request_effect_once ON request_events(request_id,effect_key)
    WHERE effect_key IS NOT NULL AND outcome<>'released'""",
    """CREATE TRIGGER discard_request_content BEFORE DELETE ON conversation_sessions
    BEGIN
        UPDATE request_events SET payload=NULL
        WHERE request_id IN (SELECT id FROM requests WHERE session_id=OLD.id);
        UPDATE requests
        SET owner='',content_expires_at=NULL,
            finished_at=CASE WHEN status='awaiting_user' THEN updated_at ELSE finished_at END,
            status=CASE WHEN status='awaiting_user' THEN 'cancelled' ELSE status END
        WHERE session_id=OLD.id;
    END""",
)
