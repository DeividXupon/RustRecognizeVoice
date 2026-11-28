#!/usr/bin/env python3
"""Enforce Xupon's implementation-line budget for handwritten source files."""

import ast
import io
import json
import sys
import tokenize
from pathlib import Path

from pygments import lex
from pygments.lexers.rust import RustLexer
from pygments.lexers.shell import BashLexer
from pygments.token import Comment, String

ROOT = Path(__file__).resolve().parents[1]
LIMITS = ROOT / "config/line-limits.json"
SOURCES = ("frontend", "backend", "native/audio-host/src", "scripts", "tests")
WARNING = 250
CEILING = 400


def python_lines(source: str) -> int:
    """Count physical Python implementation lines while excluding comments and actual docstrings."""
    docstrings: set[tuple[int, int]] = set()
    physical_lines = source.splitlines()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                line = physical_lines[first.value.lineno - 1]
                column = len(line.encode("utf-8")[:first.value.col_offset].decode("utf-8"))
                docstrings.add((first.value.lineno, column))
    ignored = {tokenize.ENDMARKER, tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE, tokenize.NL, tokenize.COMMENT}
    occupied: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in ignored or token.start in docstrings:
            continue
        for offset, piece in enumerate(token.string.splitlines()):
            if piece.strip():
                occupied.add(token.start[0] + offset)
    return len(occupied)


def implementation_lines(path: Path) -> int:
    """Count handwritten source lines using the parser or lexer for the file's language."""
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        return python_lines(source)
    lexer = RustLexer() if path.suffix == ".rs" else BashLexer()
    occupied: set[int] = set()
    line = 1
    for kind, value in lex(source, lexer):
        pieces = value.split("\n")
        if kind not in Comment and kind not in String.Doc:
            occupied.update(line + offset for offset, piece in enumerate(pieces) if piece.strip())
        line += len(pieces) - 1
    return len(occupied)


def main() -> int:
    """Enforce the default ceiling and require inherited file budgets to shrink with the implementation."""
    limits: dict[str, int] = json.loads(LIMITS.read_text(encoding="utf-8"))
    failed = False
    paths = {path for directory in SOURCES for path in (ROOT / directory).rglob("*")
             if path.suffix in {".py", ".rs", ".sh"} and "target" not in path.parts}
    paths.update((ROOT / "native/audio-host").glob("*.py"))
    for path in sorted(paths):
        name = path.relative_to(ROOT).as_posix()
        lines = implementation_lines(path)
        limit = limits.pop(name, CEILING)
        if lines > limit or (limit > CEILING and lines < limit):
            # A shrinking legacy file ratchets down to its new count in the same change.
            print(f"error: {name}: {lines} implementation lines (budget {limit})", file=sys.stderr)
            failed = True
        elif lines > WARNING:
            print(f"warning: {name}: {lines} implementation lines (budget {limit})")
    if limits:
        print("Remove missing source files from the size baseline:", *limits, file=sys.stderr)
        failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
