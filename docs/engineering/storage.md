# Installation storage

The voice worker, local dashboard and maintenance commands share `data/xupon.sqlite3` under the installation root. The panel exposes the assistant's current state, a filterable timeline, per-turn service and tool calls, the active conversation and its citations, calendar and reminder status, and household profiles. Preferences can be saved from the panel. [Dashboard and process protocol](frontend-worker.md#local-web-dashboard)

## Database

Python owns SQL and schema upgrades. Features preserve the transaction boundaries for their data. Connections enable foreign keys and use WAL to allow dashboard queries while the worker writes. The installation lease limits each household database to one listening process. The database file is owner-readable and owner-writable. [Connections](../../backend/xupon/storage/database.py) · [Schema](../../backend/xupon/storage/schema.py)

Write connections wait up to five seconds for a busy database lock. A transaction acquires the writer lock before running its updates, so a queued request checkpoint can wait for memory or telemetry to finish without replaying its work.

Xupon opens format 6 databases and upgrades earlier formats in a transaction. The schema retains both historical routing traces and progressively committed request checkpoints. If a database uses a newer format, the terminal shows the database version and the highest version the executable supports. Open that installation with a compatible Xupon build. If another process holds the installation lock, the terminal asks you to close that process first.

- Executions identify each worker generation, including restarts caused by preferences. A turn ID includes its execution, so process-local counters can restart without collisions. Logs, wake outcomes, tool executions, and provider calls refer to those records.
- Calendar edits and their reminder jobs commit together. A removed event detaches the reminder's event reference and retains the original event key, delivery state, and destination until the scheduler resolves cancellation.
- A household profile owns its subscriptions, notification tests, speaker associations and enrollment metadata. The voice registration WAVs are stored under `data/people/`. The dashboard shows enrollment counts and delivery states. Credentials, secret verifiers and private notification topics are handled within the local services.

## Settings

Regional and provider preferences are scoped to the selected `XUPON_CONFIG_DIR`. The database overlays the shipped defaults. Explicit launch flags, process variables and the launcher's `.env` select overrides in that order. The voice process loads a consistent snapshot at startup. Each settings revision stores the names of changed fields and its application result. Readiness applies the revision used by the actual worker generation. Saving during a turn defers the restart until the voice interaction is idle.

The wake-word selection and uploaded model names belong to the installation. Uploaded ONNX classifiers live in `data/wake-models/` under their content digests. Repeating an upload of the same bytes reuses the stored entry. Model selection uses the worker's settings revision and idle restart.

Audio cue profiles store local texts by speech language in SQLite. Generated recordings live under `data/audio-cues/`. The repository ships a read-only default profile in the worker assets. A fresh installation selects that profile. A saved selection takes priority, and a previously installed audio catalog in `config/waiting-audio*.json` or the private `data/audio-cues/personal/` directory is available as the personal profile before profile settings are first saved.

ElevenLabs, Kilo Gateway, Groq and OpenRouter keys are stored in private credential files or supplied through the environment. The dashboard saves the Kilo, Groq and OpenRouter keys at `data/dashboard/<provider>/api-key` with owner-only access. The dashboard saves Google ADC under `data/dashboard/google/` within the installation. An explicit `GOOGLE_APPLICATION_CREDENTIALS` can select another file. The dashboard shows only the configured status.

## Conversation and diagnostics

The conversation stores accepted text turns and cited public links. A private registration or secret verification response is processed by its separate voice workflow. Explicit conversation reset or expiration also removes the associated sources and pending identity requests. For an active context, the assistant can recover saved turns after restarting. A source link is available in the conversation and in its diagnostic turn while the context is active.

The Sessions page reads a local SQLite history of conversation dates, interaction counts and topic summaries of up to 1,350 characters. The active session can restore its routing summary after restarting, with its prior speaker scopes. A session enters the history when it expires or a new conversation replaces it. Its recap and metadata remain visible for 30 days after it ends. The transcript and sources follow the active context lifetime.

The technical history covers the last 30 days. Service calls retain their operation, timing, result, internal code and numeric usage when available. The `provider_calls.diagnostics` column stores reported error bodies with credentials masked. The dashboard displays the returned JSON or text and marks bodies exceeding 64 KiB as truncated. HTTP status, provider code and retry delay appear when available. If no error body is available, the diagnostic record displays the available transport or local error message. Successful calls store selected fields such as the validated route or tool name and token counts. Request bodies and successful generated text are excluded from diagnostic capture. Older records display the details captured at the time of the call.

The routing trace follows the retention of its parent turn. It records stage codes and the route and function identifiers observed at that stage. Input audio levels are used for live display. The storage queue is bounded so a failure writing diagnostics can be reported without stalling audio capture. Turn timings are in milliseconds relative to the turn's start. Absolute timestamps are Unix seconds.

### Request journal

Each logical request has a stable ID. The `requests` table stores state and its replan budget. `request_turns` links the original utterance and later clarification or confirmation turns to the existing turn diagnostics. `request_events` stores ordered checkpoints, attempt numbers, elapsed milliseconds, and validated payloads. Activity shows lifecycle, decision, tool and retry metadata and aggregates the provider token counts reported for the linked turns. On the Xupon host, the dashboard can read one checkpoint's structured payload from the installation database while its context is active. [Request journal](../../backend/xupon/storage/requests.py) · [Schema](../../backend/xupon/storage/schema.py)

Each output has its own checkpoint under the same request ID. Input, resolved context and structured intent record the evidence before execution. Each attempt records its policy, the execution counters, each tool result, the candidate reply, and each evaluation as they become available. A replan records the updated counters for the next attempt. An action blocked as a duplicate or repeated strategy records a result without a dispatch retry number. The final response is a separate checkpoint. [Request checkpoints](../../backend/xupon/conversation/requests/checkpoints.py) · [Tool result records](../../backend/xupon/conversation/requests/actions.py)

Each stage commits before the next stage uses its result. A follow-up is journaled when received. If it resumes a waiting request, SQLite attaches its turn and context checkpoints to that request in a transaction. A cancelled admission or continuation closes the associated request once its write settles. A state-changing action needs a durable reservation before dispatch. Cancellation before the caller receives a reservation releases it without dispatching. A calendar edit and its committed receipt share a transaction. A worker exit retains confirmed receipts and marks unfinished effects as uncertain so they cannot be replayed automatically. Waiting requests can resume in their original speaker or keyboard scope while their conversation is active.

Request payloads exclude proof fields, mask known credentials, and suppress text containing a private notification topic. A payload that exceeds 64 KiB stores a truncation marker. Session reset and expiration remove old payloads and end suspended requests. A reset request itself moves with its current utterance to the fresh session. A request outside a conversation retains its protected payload for up to 15 minutes. Technical records follow the 30-day diagnostics retention.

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
