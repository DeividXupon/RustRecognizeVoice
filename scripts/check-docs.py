#!/usr/bin/env python3
"""Check offline Markdown links and the in-source contracts for typed Python code."""

import ast
import os
import subprocess
import sys
import tomllib
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from github_slugger import GithubSlugger
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


class Page(HTMLParser):
    """Collect rendered links and heading text, including explicit HTML anchors and reference links."""

    def __init__(self, markdown: str) -> None:
        """Parse rendered Markdown and retain links, anchors and heading text for the offline checker."""
        super().__init__()
        self.anchors: set[str] = set()
        self.links: list[str] = []
        self._slugger = GithubSlugger()
        self._heading: list[str] | None = None
        self.feed(MARKDOWN.render(markdown))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Collect link targets and explicit anchors while tracking heading boundaries."""
        fields = dict(attrs)
        if tag in HEADINGS:
            self._heading = []
        if element_id := fields.get("id"):
            self.anchors.add(element_id)
        if tag == "a" and (name := fields.get("name")):
            self.anchors.add(name)
        if tag in ("a", "img"):
            link = fields.get("href" if tag == "a" else "src")
            if link:
                self.links.append(link)

    def handle_data(self, data: str) -> None:
        """Accumulate visible text for the current heading slug."""
        if self._heading is not None:
            self._heading.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize the heading anchor when its closing tag is reached."""
        if tag in HEADINGS and self._heading is not None:
            self.anchors.add(self._slugger.slug("".join(self._heading).strip()))
            self._heading = None


def repository_paths(root: Path) -> set[Path]:
    """Include tracked files, publishable local additions and the directories they establish."""
    output = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=root
    )
    files = {Path(os.fsdecode(raw)) for raw in output.split(b"\0") if raw}
    files = {path for path in files if (root / path).is_symlink() or (root / path).is_file()}
    return files | {parent for path in files for parent in path.parents}


def public_target(root: Path, path: Path, paths: set[Path]) -> Path | None:
    """Require a visible Git path before and after following a symlink, including in a dirty checkout."""
    if path not in paths:
        return None
    try:
        resolved = (root / path).resolve(strict=True).relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved if resolved in paths else None


def check(root: Path) -> tuple[int, list[str]]:
    """Validate local links and heading fragments against versionable repository files."""
    root = root.resolve()
    paths = repository_paths(root)
    pages: dict[Path, Page] = {}
    errors: list[str] = []
    for path in sorted(paths):
        if path.suffix.lower() != ".md":
            continue
        target = public_target(root, path, paths)
        if target is None:
            errors.append(f"{path}: Markdown source is unavailable in the checkout")
        elif (root / target).is_file():
            pages[path] = Page((root / target).read_text(encoding="utf-8"))

    for source, page in pages.items():
        for link in page.links:
            try:
                url = urlsplit(link)
            except ValueError:
                errors.append(f"{source}: invalid link {link!r}")
                continue
            if url.scheme == "file":
                errors.append(f"{source}: local installation link {link!r}")
                continue
            if url.scheme or url.netloc:
                continue
            url_path = unquote(url.path)
            if url_path.startswith("/"):
                destination = Path(url_path.lstrip("/"))
            else:
                destination = source.parent / url_path if url_path else source
            target = public_target(root, Path(os.path.normpath(destination)), paths)
            if target is None:
                errors.append(f"{source}: missing versionable target {link!r}")
            elif url.fragment and target in pages and unquote(url.fragment) not in pages[target].anchors:
                errors.append(f"{source}: missing heading or anchor {link!r}")
    return len(pages), errors


def source_contracts(root: Path) -> tuple[int, list[str]]:
    """Require documentation on each typed module, class and function, including private helpers.

    Overload signatures share the implementation's docstring. Reading mypy's
    source paths keeps coverage aligned when a new executable or package is added.
    """
    with (root / "pyproject.toml").open("rb") as config:
        entries = tomllib.load(config)["tool"]["mypy"]["files"]
    files: set[Path] = set()
    for entry in entries:
        path = root / entry
        files.update(path.rglob("*.py") if path.is_dir() else (path,))
    errors: list[str] = []
    for path in sorted(files):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if not ast.get_docstring(tree):
            errors.append(f"{path.relative_to(root)}:1: missing module documentation")
        for node in ast.walk(tree):
            if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if any(isinstance(decorator, ast.Name) and decorator.id == "overload"
                   for decorator in node.decorator_list):
                continue
            if not ast.get_docstring(node):
                errors.append(f"{path.relative_to(root)}:{node.lineno}: missing documentation for {node.name}")
    return len(files), errors


def main() -> int:
    """Report unreadable links and missing source contracts as actionable file locations."""
    pages, errors = check(ROOT)
    modules, missing = source_contracts(ROOT)
    errors.extend(missing)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Documentation links and Markdown anchors passed ({pages} pages).")
    print(f"In-source documentation passed ({modules} Python modules).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
