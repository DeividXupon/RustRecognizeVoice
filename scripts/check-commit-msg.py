#!/usr/bin/env python3
"""Validate Xupon's Conventional Commit subject and body separator before Git records the message."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

EMOJI_BY_TYPE = {
    "feat": "✨",
    "fix": "🐛",
    "perf": "⚡",
    "refactor": "♻️",
    "docs": "📝",
    "test": "🧪",
    "build": "📦",
    "ci": "👷",
    "chore": "🔧",
    "style": "🎨",
    "revert": "⏪",
}
SUBJECT = re.compile(r"([a-z]+)(?:\([^():!\s]+\))?!?: (.*)")
EXAMPLE = "fix(audio): 🐛 preserve queued frames after wake detection"


def message_error(message: str) -> str | None:
    """Return the first actionable format error. The body and footers belong to the author."""
    subject, _, body = message.partition("\n")
    match = SUBJECT.fullmatch(subject)
    if not match:
        return "Use a subject like 'type(scope)!: emoji summary'. The scope and ! are optional."
    kind, description = match.groups()
    if kind not in EMOJI_BY_TYPE:
        return f"Unknown type '{kind}'. Choose from {', '.join(EMOJI_BY_TYPE)}."
    required = EMOJI_BY_TYPE[kind]
    emoji, _, summary = description.partition(" ")
    # Editors may insert or omit the Unicode emoji presentation selector for the same glyph.
    base = required.removesuffix("\ufe0f")
    if emoji not in (base, base + "\ufe0f"):
        return f"Type '{kind}' requires {required} as the first word after the colon."
    if not summary or summary[0].isspace():
        return "Write a summary after the emoji, separated by one space."
    if body.partition("\n")[0].strip():
        return "Leave a blank line between the subject and any body or footer."
    return None


def clean_git_draft(message: str) -> str:
    """Let Git strip editor comments using the repository's cleanup mode and comment character."""
    cleanup = subprocess.run(
        ["git", "config", "--get", "commit.cleanup"],
        capture_output=True,
        encoding="utf-8",
    ).stdout.strip()
    # Git sets GIT_EDITOR=: when -m or -F supplies the final message without an editor.
    if cleanup == "strip" or (
        cleanup in ("", "default") and os.environ.get("GIT_EDITOR") != ":"
    ):
        return subprocess.run(
            ["git", "stripspace", "--strip-comments"],
            input=message,
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout
    return message


def main() -> int:
    """Check Git's message file without writing it and explain how to correct a rejected commit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "message_file", type=Path, help="UTF-8 commit message file supplied by Git"
    )
    parser.add_argument(
        "--git-cleanup", action="store_true", help="honor editor comments in a Git hook"
    )
    args = parser.parse_args()
    try:
        message = args.message_file.read_text(encoding="utf-8")
        error = message_error(clean_git_draft(message) if args.git_cleanup else message)
    except (OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        print(f"Could not read the Git commit message: {exc}", file=sys.stderr)
        return 1
    if error:
        print(f"Invalid commit message: {error}\nExample: {EXAMPLE}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
