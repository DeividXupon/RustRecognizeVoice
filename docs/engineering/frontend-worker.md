# Change the terminal or its worker protocol

The terminal renders the state reported by the Python worker. For a visual change such as how a forecast appears, start in the relevant panel. For a new command or state transition, trace it across both ends of the pipe.

## Terminal and worker

1. Keyboard and mouse input are handled in the Rust frontend. The backend client sends commands and decodes events. The dashboard owns live turn and playback display state. Independent panels own their selection and navigation. [Interaction code](../../frontend/src/interaction/) · [Panels](../../frontend/src/panels/) · [Rust wire types](../../frontend/src/backend_client/protocol.rs)
2. The Python worker accepts newline-delimited JSON through stdin and publishes events on stdout. Use stderr for diagnostics. Each command carries a `command` discriminator and each event an `event` discriminator. A panel’s `request` ID correlates the response even when voice turns change. For example, a calendar view request names a date, while the calendar feature owns the actual query. [Python decoder and event emitter](../../backend/xupon/bootstrap/protocol.py) · [Command and event fixtures](../../contracts/terminal-worker.json)
3. Extend the corresponding fixture and both language tests when changing the wire contract. A threshold adjustment is sent to the worker, which confirms settings and publishes accepted wakes. The Rust detection reference checks parity with the policy. [Shared wake sequences](../../contracts/wake-policy.json) · [Rust reference](../../frontend/src/interaction/detection_reference.rs) · [Python wake policy](../../tests/backend/wake/domain/test_wake_policy__wakepolicy.py) · [Python wire contract](../../tests/contracts/terminal_worker/test_wake_policy__wirecontract.py)

## Native host and distribution

The Windows host exchanges length-prefixed packets with the worker. Capture packets carry device generation, sequence and PCM. Output control and playback acknowledgements are associated with a turn. A disconnected device can produce late packets, so keep these identifiers intact when changing the framing. The terminal receives derived levels and status through its separate JSON protocol. [Native packet codec and tests](../../native/audio-host/src/protocol.rs) · [Python host tests](../../tests/contracts/audio_host/test_audio_host.py)

The host follows the Windows default input and output for the console role. Endpoint changes reopen the devices and invalidate queued audio for the old generation. During playback, wake detection depends on a usable echo-cancellation reference and timestamps. Use the host fixture for framing and test the real devices for acoustic behavior. [Windows endpoint changes](https://learn.microsoft.com/en-us/windows/win32/api/mmdeviceapi/nn-mmdeviceapi-immnotificationclient) · [Sonora audio processing](https://docs.rs/sonora/0.3.0/sonora/)

The Cargo build collects Python package files recursively and embeds the worker and its resources in the terminal executable. The launcher materializes a private snapshot per process and starts the worker with Python’s module entry point. Exercise the packaged process when changing a path or resource. Running a module from the checkout alone cannot detect a missing embedded file. [Build manifest](../../frontend/build.rs) · [Launcher](../../frontend/src/backend_client/launcher.rs) · [Packaged smoke test](../../tests/package_smoke.py)

```sh
cargo test --locked
cargo test --manifest-path native/audio-host/Cargo.toml --locked
.venv/bin/python scripts/test-backend.py test_wake_policy test_audio_host
cargo build --locked
.venv/bin/python tests/package_smoke.py target/debug/xupon
```

The smoke test opens a terminal with disposable configuration and synthetic devices. It covers both conversation modes, device listing and the bilingual demo. Use the [troubleshooting guide](../guides/troubleshooting.md) for testing actual audio devices.

## Local web dashboard

Ordinary assistant sessions serve the responsive Shadcn Admin interface from the Rust executable on TCP port 8765. The terminal footer displays its LAN URL. Server-sent events carry the live microphone chart, voice phase and current interaction. SQLite supplies the timeline, turn details, sources, agenda, people, and settings history. The web server can report a failure while the voice worker restarts. [Installation storage](storage.md)

Open Activity to filter state changes, accepted wake events, audio devices, tool calls and provider attempts. Focus or hover over an underlined label for its explanation. The **Hide generic logs** switch filters out routine worker lifecycle logs, generic worker notices and stderr warnings before pagination. Errors and specific warnings stay visible. Open a turn to inspect its measured stages and sources. Expand a row under **Service calls** to see the operation, internal error code and syntax-highlighted JSON for the response or diagnostic record. The Conversation page loads the current context and its expiration. Sessions lists the active conversation and the sessions that ended in the last 30 days, with dates, interaction counts and saved topic summaries. The active entry links back to Conversation. Calendar and People are read-only views. Configuration writes wait for capture, generation and playback to finish before the worker cycles. The browser sees when the settings were saved and which revision completed.

The interaction flowchart is visible whenever the turn has recorded stages. It uses milestones, service calls and tool executions. Selecting a stage shows its evidence. Speaker identification and waiting audio appear on branches alongside the main voice path. Select **Intent steps** or the **Intent decision** stage to follow the recorded routing path in order. The view includes classifications and their route identifiers, retries with context, validated tool calls, transcript recovery, clarifications, conversational fallback, and dispatches when they occur. Service and tool records supply durations and outcomes. Routing events record route and function identifiers. The dashboard can also show intent steps from service records when a turn has only those records. [Org Chart](https://github.com/bumbeishvili/org-chart) · [Routing](intent-routing.md#follow-a-request)

The timeline shows two milestones per row in chronological order. Capture start is the time origin for the grid. Each displayed milestone centers its name in a colored bar and shows the elapsed time in seconds beside the bar. The summary bar divides the time up to the last recorded milestone into successive intervals. Simultaneous milestones share a position, and overlapping service durations remain visible in their own call details. [Voice timing](voice-interaction.md#measure-audio-delivery)

Google authorization runs `gcloud` with a temporary Cloud SDK profile and writes ADC to the installation's private credential directory. The dashboard checks this file for connection status and the worker loads it directly for Google API calls. An explicit `GOOGLE_APPLICATION_CREDENTIALS` selects the file for both processes and locks dashboard authorization. The Services page groups voice input and output under **Audio**, speaker identification under **People**, and intent and replies under **Interpretation and response**. API keys have a separate card. Each service card header has one button showing a gear and the adapter icons in execution order. Select the button to add, move or remove a backup and edit its model. A single save applies edits across the cards. Hover, focus or tap the information icon beside each card title to read its description and any setup notes for the selected adapters, including local model downloads and provider quotas.

On wide screens, the service cards fill two thirds of the settings area. The API key card stays visible beside them during scrolling and labels each selected service's key as required or optional. On narrow screens the cards share one column. The Intent and Replies cards put the provider and model on one row. The model field gets twice the width of the provider field. A tag below each provider selector opens the selected provider’s project in a new tab. The three voice selectors have a square external link to the selected project. Provider selectors show bundled brand marks when space permits. The model selector uses the publisher identified by the model ID when a mark is available. [Lobe Icons](https://github.com/lobehub/lobe-icons/tree/05260484d9f4de68f90cc87a634ae68fa4043efd/packages/static-svg)

The dashboard is available to devices on the accepted private subnet. Requests use the displayed IP, and browser writes require that exact origin.

Service options carry a location tag. **Local** covers inference on the installation, including a loopback service. **Cloud** identifies a first-party cloud service such as ElevenLabs or Google. **Remote** identifies an external model gateway such as Groq, Kilo Gateway or OpenRouter.

The web source and upstream attribution live under `web/`. Use Node.js 22.12 or later. Run `npm ci` and `npm run build` there after editing the UI, then include the updated `dist/` with the source. Cargo embeds that directory. End users run the packaged executable directly. [Shadcn Admin](https://github.com/satnaing/shadcn-admin)
