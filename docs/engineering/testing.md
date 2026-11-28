# Find and run a behavior test

From the checkout, run `make test-list` to see the feature names. With `MODULE=routing` the listing shows each behavior, its source, the code that owns it, the test location and a command to reproduce it. The module catalog links suites to owners. The scenario text lives with the test.

```sh
make test-list MODULE=routing
make test CASE=routing.retry_after_dispatch
make test MODULE=routing
make test-e2e FLOW=voice_interruption
make test-e2e FLOW=calendar_navigation
make test-e2e FLOW=packaged_startup
```

Use `make test-catalog` to check the catalog against the files in the checkout. An unknown selector or an empty selection exits with an error. The existing Python entry point also accepts a short module name, class or method, for example `.venv/bin/python scripts/test-backend.py test_pipeline`.

## Behavior and evidence

Document each test in English, in the Python test's docstring or Rust `///` documentation. State **Given** (input and initial state), **When** (the action) and **Then** (observable result). Include errors and forbidden side effects when applicable. Add a `Source:` line pointing to a versioned guide, a shared contract or the record of a previously validated behavior. A past regression test can establish historical behavior when its assertion and provenance are identifiable. A new rule requires independent product evidence. Resolve ambiguous expectations before encoding them.

For example, the routing retry case counts commands at the device boundary. Its docstring records the reason for that assertion. [Intent routing](intent-routing.md#follow-a-request)

```python
"""Given an isolated router with observable device calls,
When a dispatched turn is retried after writer failure or cancellation,
Then the device receives its command exactly once.

Source: docs/engineering/intent-routing.md#follow-a-request
"""
```

Migrated cases can cite the lines of the previously accepted test at a specific Git commit. Catalog validation reads that revision from local Git history. In a shallow clone, fetch the history with `git fetch --unshallow` before running the validation.

1. Describe the expected inputs, results, errors and forbidden effects in the test documentation.
2. Run the existing relevant cases and record the starting result.
3. Add the smallest case that reproduces the defect or missing rule.
4. Observe its assertion fail for the expected reason. An import or setup failure provides no behavioral evidence.
5. Implement the change and rerun the individual case.
6. Run the affected module, include both consumers of a changed contract, and review the diff against the original criteria.

Explain changes to assertions, removals and updated screenshots in the change description with reference to the expected behavior. For a relocation, show that the same cases and assertions are discovered. For a small wording or appearance edit, a targeted render check is sufficient.

## Test boundaries

Keep pure rules and use cases in the consuming feature. Substitute external services at their ports. Exercise SQLite transactions with a temporary database and check wire formats against shared fixtures on both sides. Keep provider-specific cases grouped by capability and provider. Rust interaction tests send input or worker events. Rendering tests inspect terminal cells. Use E2E for complex behavior or a result that requires multiple features to work together.

| Scope | Where a new test belongs |
| --- | --- |
| Feature rule, use case or integration | `tests/backend/<feature>/domain/`, `application/` or `integration/` |
| Provider SDK or transport | `tests/backend/adapters/<capability>/<provider>/` |
| Shared boundary | `tests/contracts/<boundary>/` and the corresponding Rust consumer for a cross-process contract |
| Terminal input and rendering | The owning Rust module's tests, with separate interaction and render suites for panels |
| Packaged workflow | `tests/e2e/`, with shared drivers in `tests/support/` |

Register each new suite with its implementation path in the feature's TOML file under `tests/catalog/`. The runner discovers individual cases from their definitions and reads the behavior from their documentation. CI also compares the catalog against native unittest and Rust test discovery. Use an explicit alias when two cases in a module would have the same selector. [Routing catalog](../../tests/catalog/routing.toml)

During implementation, run the case, then the module. Pre-commit checks staged formatting, fast lint and secrets, and runs small routing or catalog tests when matching files change. CI runs the full build, type, architecture, contract and regression checks. Use the [live provider and hardware guide](live-tests.md) for checks that exercise external accounts, public endpoints or physical devices.

## Test diagnostics

Each run prints its directory under `logs/tests/`. Open `summary.json` in the runner's directory for pass, fail and skip counts, elapsed time and the reproduction command for each case. Python writes `unittest.log`. Failed Rust cases retain `rust.log`, and render failures retain the terminal cells in `screen.svg`.

Terminal E2Es use a disposable household and synthetic devices. On failure, inspect `screen.png`, `screen.txt` and the timestamped `events.json`. The bundle includes worker, device and pipeline metrics logs when the scenario produced them. Voice interruption also retains a short `screen.mp4` to show event order. GitHub Actions keeps the test reports for seven days, including failed runs. [CI workflow](../../.github/workflows/check.yml)
