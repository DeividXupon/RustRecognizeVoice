# Working on Xupon

Use the row for the behavior you are changing. The guide links to the implementation and explains the decisions behind its tests. Run commands from the repository root.

| Task | Read first | Verify |
| --- | --- | --- |
| Replace TTS, STT, the writer or the intent model | [Provider contracts and registration](docs/engineering/providers.md) | [Provider contract tests](tests/backend/test_provider_contracts.py) |
| Change activation, sensitivity or the classifier | [Detector settings and false-activation evidence](docs/wake-word.md) | [Wake policy tests](tests/backend/test_wake_policy.py) and the guide’s recording evaluation |
| Change capture, interruption, memory or playback | [Voice interaction](docs/engineering/voice-interaction.md) | [Turn tests](tests/backend/test_pipeline.py) and [memory tests](tests/backend/test_conversation_memory.py) |
| Add a tool or change how a request resumes | [Intent routing](docs/engineering/intent-routing.md) | [Coordinator tests](tests/backend/test_route_coordinator.py) and [identity tests](tests/backend/test_routed_identity.py) |
| Change the terminal, worker messages or native audio host | [Frontend and worker protocol](docs/engineering/frontend-worker.md) | [Wire fixtures](contracts/terminal-worker.json) and [packaged smoke test](tests/package_smoke.py) |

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

With CocoIndex initialized and Repomix available through its CLI, Bun or npx, enable the hook once per clone.

```sh
git config --local core.hooksPath .githooks
```

After Git creates a commit, the hook runs `repomix --compress` and `ccc index` to refresh the local indexes. [Post-commit hook](.githooks/post-commit)

## Conventions

Follow the [commit conventions](docs/engineering/commits.md) for atomic local commits, type-specific emoji, safe staging and benchmark evidence. For complex changes, record the motivation, implementation and validation in the commit body.

- Keep business decisions in the consuming feature. Place vendor SDKs, auth and transport under `backend/xupon/adapters/<capability>/<provider>/`. Wire the implementation in bootstrap. The [architecture map](docs/architecture.md) identifies the owners.
- Use English for code and technical docs. Add types at public boundaries and validate external input. Explain units, failure behavior and the reason for a threshold where that knowledge affects a change. Keep user-facing language in the locale catalogs.
- Split handwritten Rust, Python and shell files by responsibility. The checker warns above 250 implementation lines and enforces 400 for new files. Inherited ceilings shrink with the code. Run strict mypy on the entire worker, maintenance scripts and package diagnostics. Document modules, types and functions in English next to their definitions. Use signatures for types and prose for units, ownership, failure behavior and decision rationale. [Size check](scripts/check-size.py) · [Type check](scripts/check-types.py)
- Use public templates and synthetic fixtures in examples and tests. A contributor supplies their own classifier, credentials, recordings and household settings. When behavior changes, update its guide in the same change. [Documentation index](docs/index.md)

## Verify a change

After [installing the development environment](docs/guides/installation.md), install the test dependencies. Run an individual backend suite by module name, then run the repository checks before submitting.

```sh
.venv/bin/python -m pip install -r backend/requirements-dev.txt
.venv/bin/python scripts/test-backend.py test_provider_contracts
bash scripts/check.sh
```

The [CI workflow](.github/workflows/check.yml) lists the shared ONNX models and native libraries used by the full suite. For documentation-only edits, run `.venv/bin/python scripts/check-docs.py` to check local links, anchors and Python source documentation offline.
