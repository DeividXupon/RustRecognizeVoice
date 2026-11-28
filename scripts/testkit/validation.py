"""Validate suite coverage and offline evidence from public contracts or accepted revisions."""

import re
import subprocess
from functools import lru_cache
from pathlib import Path

from markdown_page import Page
from testkit.catalog import ROOT, Case

# Frozen GitHub line links are the record of previously validated cases moved in this migration.
PERMALINK = re.compile(
    r"https://github\.com/DeividXupon/(?:xupon-assistant|RustRecognizeVoice)/blob/([0-9a-f]{40})/([^#]+)#L(\d+)(?:-L(\d+))?"
)


@lru_cache
def revision_lines(root: Path, commit: str, path: str) -> int:
    """Check immutable references against Git itself, without HTTP requests in CI."""
    result = subprocess.run(
        ["git", "show", f"{commit}:{path}"], cwd=root, capture_output=True
    )
    if result.returncode:
        raise ValueError(
            f"Missing historical source {commit}:{path}. Fetch the repository history to validate it."
        )
    return len(result.stdout.splitlines())


@lru_cache
def anchors(path: Path) -> set[str]:
    """Use the same rendered GitHub-style headings as the repository's documentation checker."""
    return Page(path.read_text(encoding="utf-8")).anchors


def validate_source(source: str, root: Path = ROOT) -> None:
    """Resolve in-repository evidence and reject dangling heading or revision-line references."""
    if match := PERMALINK.fullmatch(source):
        length = revision_lines(root, match[1], match[2])
        if 1 <= int(match[3]) <= int(match[4] or match[3]) <= length:
            return
        raise ValueError(f"Missing source lines: {source}")
    name, _, fragment = source.partition("#")
    path = (root / name).resolve()
    if Path(name).is_absolute() or not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Missing or non-repository source: {source}")
    if fragment and (path.suffix != ".md" or fragment not in anchors(path)):
        raise ValueError(f"Missing source heading: {source}")


def validate(cases: list[Case]) -> None:
    """Ensure new suites cannot silently escape the catalog, including colocated Rust tests."""
    from livekit.catalog import validate_coverage

    validate_coverage()
    paths = {c.path for c in cases}
    discovered = set(Path("tests").glob("**/test_*.py"))
    discovered.update(
        path
        for area in (
            "frontend/src",
            "frontend/tests",
            "native/audio-host/src",
            "native/audio-host/tests",
        )
        for path in Path(area).rglob("*.rs")
        if "#[test]" in path.read_text()
    )
    if difference := paths ^ discovered:
        raise ValueError(
            f"Catalog differs from test discovery: {sorted(str(p) for p in difference)}"
        )
    public = set(
        subprocess.check_output(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
        )
        .decode()
        .split("\0")
    )
    for source in {case.source for case in cases}:
        validate_source(source)
        if (
            not PERMALINK.fullmatch(source)
            and (ROOT / source.split("#")[0]).resolve().relative_to(ROOT).as_posix()
            not in public
        ):
            raise ValueError(f"Source must be versionable: {source}")
