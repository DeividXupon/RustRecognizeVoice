# Commit conventions

Write each commit so another contributor can tell what changed from the log and can review or revert it independently.

## Message format

```text
<type>[(<scope>)][!]: <emoji> <summary>
```

Brackets mark optional elements. Use a lowercase type and its emoji from the table. Omit the parentheses when there is no scope. A scope is a single name such as `audio`, `routing` or `tooling`. Place an optional `!` immediately before the colon for a breaking change. Use one space after the colon and one after the emoji. Write the summary in English, starting with an imperative verb and naming the observable change. [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/)

| Type | Emoji | Use for |
| --- | --- | --- |
| `feat` | ✨ | New behavior |
| `fix` | 🐛 | A correction to existing behavior |
| `perf` | ⚡ | A performance improvement |
| `refactor` | ♻️ | A structural change that preserves behavior |
| `docs` | 📝 | Documentation |
| `test` | 🧪 | Test coverage or fixtures |
| `build` | 📦 | Packaging, build tooling or dependencies |
| `ci` | 👷 | Continuous integration |
| `chore` | 🔧 | Repository maintenance |
| `style` | 🎨 | Source formatting |
| `revert` | ⏪ | Reverting a previous commit |

```text
fix(audio): 🐛 preserve queued frames after wake detection
docs: 📝 explain how to select a speech provider
```

Separate the subject from any body or footers with a blank line. A `BREAKING CHANGE:` footer can describe the migration with or without `!`. For example, a proposed protocol change could read

```text
feat(protocol)!: ✨ require a turn ID on playback events

BREAKING CHANGE: Frontends must include the active turn ID when acknowledging playback.
```

## Atomic changes

Give the commit one purpose. Include the implementation, regression test and guide together when they establish the same behavior. Split unrelated fixes or formatting into separate commits. Read the staged diff and check that reverting it would undo just the change named in the subject.

## Complex changes

For a complex change, use the following three sections in the English commit body. Record the checks actually run and their outcomes. A reviewer should be able to reproduce the validation from this entry.

```text
Why
<What problem or product requirement motivated the change?>

Implementation
<Which decision changed the behavior, and why was it chosen?>

Validation
<Command or case run, observed result and any remaining limitation.>
```

## Performance evidence

When changing a performance-sensitive path, run the relevant workload even if the commit type is `fix` or `refactor`. Use `make bench-list MODULE=voice` to inspect the cases.

| Changed behavior | Workload | Evidence to inspect |
| --- | --- | --- |
| Worker startup or model loading | `voice.startup` | Time to ready signals and peak memory |
| Continuous capture or wake processing | `voice.idle` | CPU use, steady memory and lost frames |
| Routing, tool dispatch or SQLite writes during a turn | `voice.turn` | Turn-stage latencies and dispatch count |
| Interruption, recovery or long-running resource use | `voice.soak` | Interruption latency, frame loss and memory growth |

In `Validation`, record the benchmark command, case and profile, report ID, measured value with units and outcome. For example, `make bench CASE=voice.turn PROFILE=smoke AUDIO=replay` runs a short offline turn. For an improvement claim, compare baseline and candidate on the same host, profile and audio mode and include both report IDs. Record `failed` or `inconclusive` with the observed cause if that is the outcome. Obtain explicit permission before accessing the owner's benchmark hardware over SSH.

## Agent workflow

Agents may create local commits once they can isolate and validate their own change.

1. Inspect `git status --short`, `git diff` and `git diff --cached` before staging. Obtain authorization before including any pre-existing user work. Preserve existing staged changes.
2. Stage named paths with `git add -- path/to/file`, or select just the intended hunks with `git add -p -- path/to/file`. Never use `git add .` indiscriminately.
3. Read `git diff --cached` again. Confirm that the files and message contain no secrets, credentials or tokens, and that the subject covers the entire staged change.
4. Commit with the configured hooks enabled. Never pass `--no-verify` to skip validation. Correct a rejected message or failing check and retry.
5. Obtain explicit permission before rewriting history, including amending a commit, rebasing published or local work, or force-pushing.

## Local hook

Run `make setup` from the repository root to install the development hooks. For a standalone installation in an existing virtual environment, run `.venv/bin/python -m pip install 'lefthook>=2,<3'` and `.venv/bin/lefthook install commit-msg`. Git passes the proposed message file to the validator before creating the commit. Edit Git-generated merge and revert subjects to follow the same format. [Hook configuration](../../lefthook.yml) · [Git commit-msg hook](https://git-scm.com/docs/githooks#_commit_msg)

The hook checks the type, optional scope and breaking marker, emoji, summary presence and separation from the body. On rejection it prints a reason and an example. It leaves the draft intact for editing. The author and reviewer assess atomicity, English wording, the rationale and benchmark evidence.

To check a draft directly, run `python3 scripts/check-commit-msg.py path/to/message`. To exercise the installed hook in a disposable repository, run `make test CASE=tooling.git_rejects_a_mismatched_commit_emoji`. [Validator](../../scripts/check-commit-msg.py) · [Commit policy tests](../../tests/tooling/test_commit_messages.py)
