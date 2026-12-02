# Xupon architecture

Xupon runs as one local installation. The Rust terminal owns controls and presentation. A Python worker owns the wake decision, the conversation and its tools. For streaming on Windows, a native Rust host supplies device I/O and echo cancellation. Cargo embeds the worker in the terminal executable so the two ship together.

## Where a change belongs

| Behavior | Owner |
| --- | --- |
| Terminal input, dashboard, eyes and turn display | [Frontend interaction](../frontend/src/interaction/) |
| Calendar, weather, notifications and recording screens | [Frontend panels](../frontend/src/panels/) |
| Worker process, commands and events | [Rust backend client](../frontend/src/backend_client/) and [Python protocol](../backend/xupon/bootstrap/protocol.py) |
| Microphone, wake, capture, STT, turn lifecycle, synthesis and playback | [Voice interaction](../backend/xupon/voice_interaction/) |
| History, intent recognition, text replies and tool dispatch | [Conversation](../backend/xupon/conversation/) |
| Calendar, people, reminders, weather and research rules | [Features](../backend/xupon/features/) |
| External implementations and provider selection | [Adapters by capability and provider](../backend/xupon/adapters/) and [bootstrap](../backend/xupon/bootstrap/) |
| WASAPI capture, output and DSP | [Native audio host](../native/audio-host/src/) |

A feature owns its rules, persistence and the interfaces it needs. A provider adapter implements the interface. Bootstrap connects the selected adapter at startup. For example, calendar owns the transaction that changes events and reminder jobs. The shared SQLite schema gives related records a common installation and foreign keys. [Installation storage](engineering/storage.md) The same feature can handle a panel command or a voice request. Rust, Python, Ratatui and SQLite are project choices. [Clean Architecture](https://blog.cleancoder.com/uncle-bob/2012/08/13/the-clean-architecture.html) · [Ports and adapters](https://alistair.cockburn.us/hexagonal-architecture)

## One owner for each turn

A confirmed wake starts a backend turn. STT produces the final question, the conversation selects a reply or tool, and the audio output reports playback completion. Turn IDs let the terminal discard late updates. The listening window and persisted conversation have different lifetimes. [Voice lifecycle, interruption and measurements](engineering/voice-interaction.md)

### Process boundaries

The terminal and worker exchange JSON Lines. The worker and native host use length-prefixed binary packets for control messages and audio. [Message ownership, wire fixtures and packaging](engineering/frontend-worker.md)

## Intent routing

A Context Resolver grounds the final transcript in relevant conversation evidence. Intent Understanding describes the user's objective. The Policy Engine proposes an action, reply or question using that objective and the installed capabilities. The feature dispatch executes validated calls, and the Result Evaluator can release an evaluated reply or return to policy within the configured limit. SQLite links the checkpoints to one logical request. [Request lifecycle](engineering/intent-routing.md) · [Request journal](engineering/storage.md#request-journal)

### Evaluate the router

Compare routes, observed effects and goal satisfaction on paired English and Portuguese dialogue. [Corpus, commands and scoring](engineering/intent-routing.md#evaluate-the-router)

## Replace a provider

Each cloud capability has a contract and a startup setting. [Implement and test a replacement](engineering/providers.md)

The [worker entry point](../backend/xupon/bootstrap/worker.py) selects the batch or [streaming pipeline](../backend/xupon/bootstrap/streaming_worker.py). Both voice modes use the same [request orchestrator](../backend/xupon/conversation/requests/orchestrator.py) and [tool execution](../backend/xupon/conversation/tool_execution.py).

## Automated checks

Run `make architecture` to check the dependency boundaries and `make build` to compile the worker and build the Rust executables. CI runs both checks through the full project suite. See the [scoped testing workflow](engineering/testing.md) for local changes and commit checks. The build also compiles the Windows audio host from x86-64 WSL when Windows interoperability is available. [Architecture checker](../scripts/check-architecture.py) · [Build check](../scripts/build-check.sh)

- Keep concrete adapters and the provider and HTTP packages listed by the checker out of `conversation`, `features` and `voice_interaction`. Pass providers in through feature contracts. These layers can share the worker protocol and regional settings.
- Place adapter implementations under `adapters/<capability>/<provider>/`.
- Keep path dependencies between the terminal and audio host out of their Cargo manifests. Use the process protocols for communication.

## Contributor conventions

The repository’s [development instructions](../AGENTS.md) list coding conventions, checks and the guide for each kind of change.
