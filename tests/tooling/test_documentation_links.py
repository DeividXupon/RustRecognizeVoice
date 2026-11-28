"""Exercise the offline documentation check in a Git checkout containing disposable files."""

from tests.support import CHECKOUT
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
import unittest

CHECKS = runpy.run_path(str(CHECKOUT / "scripts/check-docs.py"))

CHECK = CHECKS["check"]


class DocumentationLinks(unittest.TestCase):
    """Build temporary checkouts to verify the diagnostics a contributor will see."""

    def setUp(self) -> None:
        """Give each case its own empty repository, including an isolated index."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "--quiet")

    def git(self, *args: str) -> None:
        """Run Git in this case's checkout and fail the test on command errors."""
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def write(self, name: str, contents: str = "") -> Path:
        """Write a fixture beneath the temporary checkout and return its path."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        return path

    def test_rendered_links_resolve_across_new_and_indexed_pages(self) -> None:
        """Given a disposable repository containing technical documentation,
        When rendered links reference tracked or publishable new pages,
        Then the offline checker resolves their targets.

        References, images and duplicate heading slugs resolve in a partially staged checkout.

        Source: AGENTS.md#verify-a-change
        """
        self.write(
            "README.md",
            (
                "[guide][setup] · [repeat](/docs/Início.md#instalação-rápida-1)\n"
                "[named](docs/Início.md#old-heading) · [directory](docs/)\n"
                "![image](docs/image.svg) · [outside](https://example.com/#unknown)\n\n"
                "[setup]: docs/In%C3%ADcio.md#instala%C3%A7%C3%A3o-r%C3%A1pida\n"
            ),
        )
        self.git("add", "README.md")
        self.write(
            "docs/Início.md",
            (
                "# **Instalação** `rápida`\n\n## Instalação rápida\n\n"
                '<a name="old-heading"></a>\n\n[home](../README.md)\n'
                "`[example](missing-inline)`\n\n~~~md\n[example](missing-block)\n~~~\n"
            ),
        )
        self.write("docs/image.svg", "<svg/>")
        self.assertEqual(CHECK(self.root), (2, []))

    def test_missing_anchors_ignored_files_and_deleted_targets_fail(self) -> None:
        """Given a disposable repository containing technical documentation,
        When a link references a missing heading, ignored file or deleted target,
        Then validation fails with the offending link.

        A deleted or ignored file cannot satisfy a published link, even when present in the index.

        Source: AGENTS.md#verify-a-change
        """
        self.write(".gitignore", "private/\n")
        self.write("private/local.md", "[unrelated](should-not-read)")
        removed = self.write("old.md")
        self.git("add", "old.md")
        removed.unlink()
        self.write(
            "README.md",
            "# Overview\n\n[ignored](private/local.md)\n"
            "[removed](old.md)\n[anchor](#absent)\n[escape](../other.md)\n"
            '<a href="file:///tmp/report.json">Local report</a>\n',
        )
        pages, errors = CHECK(self.root)
        self.assertEqual(pages, 1)
        self.assertEqual(len(errors), 5)
        for target in (
            "private/local.md",
            "old.md",
            "#absent",
            "../other.md",
            "file:///tmp/report.json",
        ):
            self.assertTrue(
                any("README.md:" in error and target in error for error in errors)
            )

    def test_versionable_symlink_cannot_expose_private_markdown(self) -> None:
        """Given a disposable repository containing technical documentation,
        When a tracked symlink points at private Markdown,
        Then the documentation checker rejects the target.

        Resolve a versionable symlink only when its final target is also versionable.

        Source: AGENTS.md#verify-a-change
        """
        self.write(".gitignore", "private/\n")
        self.write("private/notes.md", "[unrelated](must-stay-private)")
        (self.root / "public.md").symlink_to("private/notes.md")
        self.write("docs/guide.md", "# Open\n")
        (self.root / "alias.md").symlink_to("docs/guide.md")
        self.write("README.md", "[private](public.md) · [alias](alias.md#open)")
        pages, errors = CHECK(self.root)
        self.assertEqual(pages, 3)
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("public.md" in error for error in errors))

    def test_overloads_share_docs_and_nested_functions_require_their_own(self) -> None:
        """Given a disposable repository containing technical documentation,
        When typed definitions include overloads and a nested function,
        Then overloads share implementation docs and the nested function needs its own.

        A documented implementation covers its overloads, while a nested callback is checked separately.

        Source: AGENTS.md#verify-a-change
        """
        self.write("pyproject.toml", '[tool.mypy]\nfiles = ["worker"]\n')
        self.write(
            "worker/example.py",
            (
                '"""Example worker."""\nfrom typing import overload\n'
                "@overload\ndef parse(value: str) -> str: ...\n"
                "@overload\ndef parse(value: bytes) -> str: ...\n"
                'def parse(value: str | bytes) -> str:\n    """Decode text for the worker."""\n'
                "    def decode(data: bytes) -> str:\n        return data.decode()\n"
                "    return value if isinstance(value, str) else decode(value)\n"
            ),
        )
        modules, errors = CHECKS["source_contracts"](self.root)
        self.assertEqual(modules, 1)
        self.assertEqual(
            errors, ["worker/example.py:9: missing documentation for decode"]
        )
