"""Exercise the contributor-facing commit policy with synthetic messages and a disposable Git repo."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts/check-commit-msg.py"
EXAMPLE = "fix(audio): 🐛 preserve queued frames after wake detection"


class CommitMessageTests(unittest.TestCase):
    """Check the same message-file interface that Git hands to Lefthook."""

    def check_draft(self, message: str) -> subprocess.CompletedProcess[str]:
        """Check a UTF-8 draft in place and detect accidental changes to the author's bytes."""
        with tempfile.TemporaryDirectory() as folder:
            draft = Path(folder) / "commit message"
            original = message.encode("utf-8")
            draft.write_bytes(original)
            result = subprocess.run(
                [sys.executable, CHECKER, draft],
                cwd=ROOT,
                capture_output=True,
                encoding="utf-8",
            )
            self.assertEqual(draft.read_bytes(), original)
            return result

    def test_commit_type_selects_its_emoji(self) -> None:
        """Given the published type and emoji pairs,
        When an author checks a scoped or unscoped draft with the matching emoji,
        Then each valid subject is accepted and the draft is preserved.

        Source: docs/engineering/commits.md#message-format
        """
        for kind, emoji in (
            ("feat", "✨"),
            ("fix", "🐛"),
            ("perf", "⚡"),
            ("refactor", "♻️"),
            ("docs", "📝"),
            ("test", "🧪"),
            ("build", "📦"),
            ("ci", "👷"),
            ("chore", "🔧"),
            ("style", "🎨"),
            ("revert", "⏪"),
        ):
            for scope in ("", "(audio)"):
                with self.subTest(kind=kind, scope=scope):
                    result = self.check_draft(
                        f"{kind}{scope}: {emoji} describe the change"
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_commit_draft_preserves_body_and_breaking_footers(self) -> None:
        """Given a subject with a breaking marker, a body or a breaking footer,
        When Git supplies the draft with LF or CRLF line endings,
        Then optional prose and trailers pass through verbatim after the blank separator.

        Source: docs/engineering/commits.md#message-format
        """
        for message in (
            "feat!: ✨ require a turn ID",
            "feat(protocol)!: ✨ require a turn ID\n\nBREAKING CHANGE: supply the ID\n",
            "feat(protocol): ✨ require a turn ID\r\n\r\nBREAKING CHANGE: supply the ID\r\n",
            f"{EXAMPLE}\n\nWhy\nRecover audio after a wake call.\n\nRefs: #123\n",
            "refactor: ♻ keep capture ownership explicit",
        ):
            with self.subTest(message=message):
                result = self.check_draft(message)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_malformed_commit_returns_a_reason_and_example(self) -> None:
        """Given a missing or malformed field, a mismatched emoji or an unseparated body,
        When the author checks the draft,
        Then validation fails with a repair hint and an example and preserves the draft.

        Source: docs/engineering/commits.md#local-hook
        """
        for message, hint in (
            ("", "subject"),
            ("update audio", "subject"),
            ("Fix: 🐛 keep frames", "subject"),
            ("feature: ✨ add a switch", "type"),
            ("fix(): 🐛 keep frames", "subject"),
            ("fix(audio: 🐛 keep frames", "subject"),
            ("fix!(audio): 🐛 keep frames", "subject"),
            ("fix(audio)!!: 🐛 keep frames", "subject"),
            ("fix:🐛 keep frames", "subject"),
            ("fix: 📝 keep frames", "🐛"),
            ("fix: keep frames", "🐛"),
            ("fix: 🐛", "summary"),
            ("fix: 🐛  ", "summary"),
            ("fix: 🐛  keep frames", "summary"),
            (f"{EXAMPLE}\nRefs: #123\n", "blank"),
            (f"{EXAMPLE}\n#123\n", "blank"),
        ):
            with self.subTest(message=message):
                result = self.check_draft(message)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(hint, result.stderr)
                self.assertIn("Example", result.stderr)


class GitCommitHookTests(unittest.TestCase):
    """Exercise the installed message job without invoking other hooks or using the contributor's index."""

    def setUp(self) -> None:
        """Install the project's own Lefthook message job in a disposable Git repository."""
        folder = tempfile.TemporaryDirectory(prefix="xupon commit hook ")
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        binary = shutil.which("lefthook", path=str(ROOT / ".venv/bin")) or shutil.which(
            "lefthook"
        )
        if binary is None:
            self.fail("Install Lefthook to run the hook integration test.")
        self.env = {
            "PATH": os.pathsep.join([str(Path(binary).parent), os.environ["PATH"]]),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test Author",
            "GIT_COMMITTER_NAME": "Test Author",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
        self.command("git", "init", "--quiet")
        config = subprocess.check_output(
            [binary, "dump", "--format", "json"], cwd=ROOT, env=self.env
        )
        job = json.loads(config).get("commit-msg", {"jobs": []})
        (self.repo / "lefthook.yml").write_text(
            json.dumps({"commit-msg": job}), encoding="utf-8"
        )
        (self.repo / "scripts").mkdir()
        shutil.copyfile(CHECKER, self.repo / "scripts" / CHECKER.name)
        shutil.copytree(
            ROOT / ".lefthook/commit-msg", self.repo / ".lefthook/commit-msg"
        )
        self.command(binary, "install", "commit-msg")

    def command(
        self, *args: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Keep Git commands inside the fixture and include hook output if an operation fails."""
        result = subprocess.run(
            args, cwd=self.repo, env=self.env, capture_output=True, encoding="utf-8"
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_git_rejects_a_mismatched_commit_emoji(self) -> None:
        """Given the project's commit-msg job installed in an isolated Git repository,
        When Git receives a valid message followed by a fix with the documentation emoji,
        Then only the valid commit advances HEAD and the rejected draft is available to edit.

        Source: docs/engineering/commits.md#local-hook
        """
        self.command("git", "commit", "--allow-empty", "-m", EXAMPLE)
        first = self.command("git", "rev-parse", "HEAD").stdout
        rejected = "fix(audio): 📝 preserve queued frames"
        result = self.command(
            "git", "commit", "--allow-empty", "-m", rejected, check=False
        )
        self.assertNotEqual(result.returncode, 0, "Git accepted the mismatched emoji")
        self.assertIn("🐛", result.stdout + result.stderr)
        self.assertEqual(self.command("git", "rev-parse", "HEAD").stdout, first)
        self.assertEqual(
            (self.repo / ".git/COMMIT_EDITMSG").read_text(encoding="utf-8").strip(),
            rejected,
        )

    def test_git_distinguishes_editor_comments_from_authored_lines(self) -> None:
        """Given a repository with a custom Git comment character and a valid subject,
        When a comment follows it directly in an editor and then in a literal message,
        Then the edited commit succeeds and the unseparated authored line is rejected.

        Source: docs/engineering/commits.md#message-format
        """
        self.command("git", "config", "core.commentChar", ";")
        draft = f"{EXAMPLE}\n; editor note\n"
        (self.repo / "edited draft").write_text(draft, encoding="utf-8")
        self.command(
            "git", "-c", "core.editor=cp 'edited draft'", "commit", "--allow-empty"
        )
        self.assertEqual(
            self.command("git", "log", "-1", "--format=%B").stdout.strip(), EXAMPLE
        )
        result = self.command(
            "git", "commit", "--allow-empty", "-m", draft, check=False
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("blank", result.stdout + result.stderr)

    def test_git_hook_reads_message_paths_with_spaces(self) -> None:
        """Given a UTF-8 draft file whose path contains spaces,
        When Git passes its filename as a single hook argument,
        Then the installed job validates the exact file and leaves its contents intact.

        Source: docs/engineering/commits.md#local-hook
        """
        draft = self.repo / "message to check"
        draft.write_text(EXAMPLE, encoding="utf-8")
        self.command("git", "hook", "run", "commit-msg", "--", str(draft))
        self.assertEqual(draft.read_text(encoding="utf-8"), EXAMPLE)
