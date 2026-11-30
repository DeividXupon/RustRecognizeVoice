# Working on Xupon

Use the row for the behavior you are changing. The guide links to the implementation and explains the decisions behind its tests. Run commands from the repository root.

| Task | Read first | Verify |
| --- | --- | --- |
| Replace TTS, STT, the writer or the intent model | [Provider contracts and registration](docs/engineering/providers.md) | [Provider contract tests](tests/contracts/providers/test_provider_contracts.py) |
| Add a provider or verify a real service or device | [Live contracts and credentials](docs/engineering/live-tests.md) | `make test-catalog` and the affected case from `make test-live-list` |
| Change activation, sensitivity or the classifier | [Detector settings and false-activation evidence](docs/wake-word.md) | [Wake policy tests](tests/backend/wake/domain/test_wake_policy__wakepolicy.py) and the guide’s recording evaluation |
| Change capture, interruption, memory or playback | [Voice interaction](docs/engineering/voice-interaction.md) | [Turn tests](tests/backend/voice/application/test_pipeline__interruption.py) and [memory tests](tests/backend/memory/application/test_conversation_memory__memory.py) |
| Add a tool or change how a request resumes | [Intent routing](docs/engineering/intent-routing.md) | [Coordinator tests](tests/backend/routing/application/test_route_coordinator__routing.py) and [identity tests](tests/backend/routing/integration/test_routed_identity.py) |
| Change the terminal, worker messages or native audio host | [Frontend and worker protocol](docs/engineering/frontend-worker.md) | [Wire fixtures](contracts/terminal-worker.json) and [packaged smoke test](tests/package_smoke.py) |
| Measure startup, idle CPU and memory, turn latency or interruption on Linux | [Benchmark workloads and evidence](docs/engineering/benchmarks.md) | `make bench-list MODULE=voice` then run the affected case on the same host before and after the change |

## Codebase Navigation

Repomix packs the directory tree and compressed source into a local snapshot. Run `npx repomix` from the repository root to generate or refresh it. [Project configuration](repomix.config.json)

- Use `.ai/codebase.xml` for architectural overview.
- Treat generated indexes as potentially outdated.

### Code Search

- Use CocoIndex MCP for semantic code discovery.
- Use semantic search to locate relevant implementations.
- Use exact text search for known identifiers.
- Read original source files before modifying code.
- Treat the source code as the source of truth.

### Refresh after commits

Enable one or both indexes when setting up this clone. Repomix uses its CLI, Bun or npx with Node.js 22 or later. Select the local embedding model `Snowflake/snowflake-arctic-embed-xs` if CocoIndex prompts you. [Repomix installation](https://repomix.com/guide/installation)

```sh
make setup REPOMIX=1 COCOINDEX=1
```

Lefthook refreshes enabled indexes after each commit using `repomix --compress` and `ccc index`. Use `REPOMIX=0` or `COCOINDEX=0` with setup to disable a refresh in this clone. [Hook configuration](lefthook.yml)

## Conventions

Follow the [commit conventions](docs/engineering/commits.md) for atomic local commits, type-specific emoji, safe staging and benchmark evidence. For complex changes, record the motivation, implementation and validation in the commit body.

- Keep business decisions in the consuming feature. Place vendor SDKs, auth and transport under `backend/xupon/adapters/<capability>/<provider>/`. Wire the implementation in bootstrap. The [architecture map](docs/architecture.md) identifies the owners.
- Preserve failure details for every provider call. Record the returned error JSON or text before closing the transport, and record the available failure reason when the provider sends no body. Mask credentials and use the shared diagnostic helpers. Apply the same rule to callbacks that report errors. [Provider diagnostics](docs/engineering/providers.md#provider-failure-diagnostics)
- Use English for code and technical docs. Add types at public boundaries and validate external input. Explain units, failure behavior and the reason for a threshold where that knowledge affects a change. Keep user-facing language in the locale catalogs.
- Split handwritten Rust, Python and shell files by responsibility. The checker warns above 250 implementation lines and enforces 400 for new files. Inherited ceilings shrink with the code. Run strict mypy on the entire worker, maintenance scripts and package diagnostics. Document modules, types and functions in English next to their definitions. Use signatures for types and prose for units, ownership, failure behavior and decision rationale. [Size check](scripts/check-size.py) · [Type check](scripts/check-types.py)
- Use public templates and synthetic fixtures in examples and tests. A contributor supplies their own classifier, credentials, recordings and household settings. When behavior changes, update its guide in the same change. [Documentation index](docs/index.md)
- Ask the owner for explicit permission before connecting to their benchmark hardware over SSH. Describe the commands or measurements and keep connection details outside the repository.

## Timeless Documentation

Technical documentation describes the current state of the system.

- Explain how the system behaves. Keep implementation narratives out of technical guides.
- Replace obsolete instructions in place and delete references to behavior the system no longer supports.
- Avoid before-and-after comparisons and accounts of how a feature changed.
- Keep historical context in changelogs, commits, migration guides or architecture decision records (ADRs) when relevant.

## Verify a change

After installing the system prerequisites, run setup from the checkout to install the development dependencies and register Lefthook. [Installation guide](docs/guides/installation.md)

```sh
make setup
make test-list MODULE=routing
make test CASE=routing.retry_after_dispatch
make test MODULE=routing
```

Document the expected behavior and its source in every test. Follow the [behavior test workflow](docs/engineering/testing.md) for the baseline, failing case, fix and module regression. Use `make test-list MODULE=routing` to find the owner, test and reproduction command. Pre-commit checks staged formatting, quick lint, secrets and selected small tests. CI runs the full project checks. [Hook configuration](lefthook.yml)

Format Python files before staging them with `.venv/bin/ruff format path/to/file.py`.

For documentation-only checks, run `.venv/bin/python scripts/check-docs.py` to check links, anchors and Python source documentation offline. [CI workflow](.github/workflows/check.yml)
