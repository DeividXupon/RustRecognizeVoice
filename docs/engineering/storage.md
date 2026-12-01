# Installation storage

The voice worker, local dashboard and maintenance commands share `data/xupon.sqlite3` under the installation root. The panel exposes the assistant's current state, a filterable timeline, per-turn service and tool calls, the active conversation and its citations, calendar and reminder status, and household profiles. Preferences can be saved from the panel. [Dashboard and process protocol](frontend-worker.md#local-web-dashboard)

## Database

Python owns SQL and schema upgrades. Features preserve the transaction boundaries for their data. Connections enable foreign keys and use WAL to allow dashboard queries while the worker writes. The installation lease limits each household database to one listening process. The database file is owner-readable and owner-writable. [Connections](../../backend/xupon/storage/database.py) · [Schema](../../backend/xupon/storage/schema.py)

Xupon opens format 5 databases and upgrades earlier formats in a transaction. Format 5 retains routing trace records linked to their turns. If a database uses a newer format, the terminal shows the database version and the highest version the executable supports. Open that installation with a compatible Xupon build. If another process holds the installation lock, the terminal asks you to close that process first.

- Executions identify each worker generation, including restarts caused by preferences. A turn ID includes its execution, so process-local counters can restart without collisions. Logs, wake outcomes, tool executions, and provider calls refer to those records.
- Calendar edits and their reminder jobs commit together. A removed event detaches the reminder's event reference and retains the original event key, delivery state, and destination until the scheduler resolves cancellation.
- A household profile owns its subscriptions, notification tests, speaker associations and enrollment metadata. The voice registration WAVs are stored under `data/people/`. The dashboard shows enrollment counts and delivery states. Credentials, secret verifiers and private notification topics are handled within the local services.

## Settings

Regional and provider preferences are scoped to the selected `XUPON_CONFIG_DIR`. The database overlays the shipped defaults. Explicit launch flags, process variables and the launcher's `.env` select overrides in that order. The voice process loads a consistent snapshot at startup. Each settings revision stores the names of changed fields and its application result. Readiness applies the revision used by the actual worker generation. Saving during a turn defers the restart until the voice interaction is idle.

ElevenLabs, Kilo Gateway, Groq and OpenRouter keys are stored in private credential files or supplied through the environment. The dashboard saves the Kilo, Groq and OpenRouter keys at `data/dashboard/<provider>/api-key` with owner-only access. The dashboard saves Google ADC under `data/dashboard/google/` within the installation. An explicit `GOOGLE_APPLICATION_CREDENTIALS` can select another file. The dashboard shows only the configured status.

## Conversation and diagnostics

The conversation stores accepted text turns and cited public links. A private registration or secret verification response is processed by its separate voice workflow. Explicit conversation reset or expiration also removes the associated sources and pending identity requests. For an active context, the assistant can recover saved turns after restarting. A source link is available in the conversation and in its diagnostic turn while the context is active.

The Sessions page reads a local SQLite history of conversation dates, interaction counts and topic summaries of up to 1,350 characters. The active session can restore its routing summary after restarting, with its prior speaker scopes. A session enters the history when it expires or a new conversation replaces it. Its recap and metadata remain visible for 30 days after it ends. The transcript and sources follow the active context lifetime.

The technical history covers the last 30 days. Service calls retain their operation, timing, result, internal code and numeric usage when available. The `provider_calls.diagnostics` column stores reported error bodies with credentials masked. The dashboard displays the returned JSON or text and marks bodies exceeding 64 KiB as truncated. HTTP status, provider code and retry delay appear when available. If no error body is available, the diagnostic record displays the available transport or local error message. Successful calls store selected fields such as the validated route or tool name and token counts. Request bodies and successful generated text are excluded from diagnostic capture. Older records display the details captured at the time of the call.

The routing trace follows the retention of its parent turn. It records stage codes and the route and function identifiers observed at that stage. Input audio levels are used for live display. The storage queue is bounded so a failure writing diagnostics can be reported without stalling audio capture. Turn timings are in milliseconds relative to the turn's start. Absolute timestamps are Unix seconds.

## Upgrade an installation

On startup, the assistant imports the legacy SQLite calendar, local preferences and profile files. A valid conversation snapshot is imported while its deadline is still in the future. Migration commits the schema and import ledger with the converted records. The source files provide recovery. The diagnostic history starts at the first SQLite-enabled run.

With the assistant stopped, run this command from the checkout to perform or verify the upgrade.

```sh
PYTHONPATH=backend .venv/bin/python -m xupon.bootstrap.storage migrate
```

Supply `--root /path/to/installation` before `migrate` for a separate local installation. The command reports record counts, runs SQLite integrity checks and can be repeated. Open the dashboard on the updated executable and check that a new run appears in Activity. After verification, the old `logs/worker.log`, `logs/audio-host.log` and `logs/pipeline-metrics.jsonl` can be removed.

To associate a household member with an ElevenLabs Speaker Library ID, stop the assistant and use the following command with that profile's ID. The People page displays enrolled profiles and their voice counts.

```sh
PYTHONPATH=backend .venv/bin/python -m xupon.bootstrap.storage link-speaker PERSON_ID SPEAKER_ID
```
