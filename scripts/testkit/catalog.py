"""Read behavior descriptions from tests without importing providers or opening devices."""

import ast
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = Path("frontend")
NATIVE = Path("native/audio-host")


@dataclass(frozen=True)
class Case:
    """A public selector and the native runner's exact test name."""

    key: str
    module: str
    path: Path
    line: int
    owner: Path
    selector: str
    description: str
    source: str

    @property
    def kind(self) -> str:
        """Select the runner from the test boundary."""
        if self.path.is_relative_to("tests/e2e"):
            return "e2e"
        if self.path.suffix == ".py":
            return "python"
        return "native" if self.path.is_relative_to(NATIVE) else "frontend"

    @property
    def command(self) -> str:
        """Give contributors a command that runs exactly this case."""
        if self.kind == "e2e":
            return f"make test-e2e FLOW={self.key.split('.', 1)[1]}"
        return f"make test CASE={self.key}"


def behavior(doc: str, location: str) -> tuple[str, str]:
    """Require an ordered scenario and an independently addressable source."""
    match = re.fullmatch(
        r"Given\s+(\S.*?)\s+When\s+(\S.*?)\s+Then\s+(\S.*?)\s+Source:\s*(\S+)",
        doc.strip(),
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        raise ValueError(
            f"{location}: expected Given / When / Then and a Source: reference"
        )
    description = f"Given {match[1]} When {match[2]} Then {match[3]}"
    return " ".join(description.split()), match[4]


def python_tests(path: Path) -> list[tuple[str, str, int]]:
    """Read actual unittest methods and standalone E2E functions in declaration order."""
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    prefix = ".".join(path.with_suffix("").parts)
    tests: list[tuple[str, str, int]] = []
    for group in tree.body:
        nodes = group.body if isinstance(group, ast.ClassDef) else [group]
        owner = f"{prefix}.{group.name}" if isinstance(group, ast.ClassDef) else prefix
        for node in nodes:
            if isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and node.name.startswith("test_"):
                tests.append(
                    (f"{owner}.{node.name}", ast.get_docstring(node) or "", node.lineno)
                )
    return tests


def rust_target(path: Path) -> Path:
    """Identify the Cargo test target that owns this source or integration-test module."""
    crate = NATIVE if path.is_relative_to(NATIVE) else FRONTEND
    for directory in (crate / "tests", crate / "src/bin"):
        if path.is_relative_to(directory):
            relative = path.relative_to(directory)
            if len(relative.parts) == 1:
                return path
            stem = directory / relative.parts[0]
            sibling = stem.with_suffix(".rs")
            return sibling if (ROOT / sibling).is_file() else stem / "main.rs"
    return crate / "src/main.rs"


def rust_tests(path: Path) -> list[tuple[str, str, int]]:
    """Read attributes relative to their libtest target, including inline test modules."""
    target = rust_target(path)
    base = target.parent if target.name == "main.rs" else target.with_suffix("")
    parts = [] if path == target else list(path.relative_to(base).with_suffix("").parts)
    if parts and parts[-1] in {"mod", "main", "lib"}:
        parts.pop()
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    tests = []
    module = ""
    for index, line in enumerate(lines):
        if inner := re.match(r"mod (\w+)\s*\{", line):
            module = inner[1]
        if line.strip() != "#[test]":
            continue
        start = index
        while start and lines[start - 1].lstrip().startswith("///"):
            start -= 1
        doc = "\n".join(item.strip()[3:].strip() for item in lines[start:index])
        end = index + 1
        while end < len(lines) and lines[end].lstrip().startswith("#["):
            end += 1
        name = re.search(r"\bfn (\w+)\s*\(", lines[end]) if end < len(lines) else None
        if not name:
            raise ValueError(f"{path}:{index + 1}: expected a named Rust test")
        scope = [module] if line[0].isspace() and module else []
        tests.append(("::".join([*parts, *scope, name[1]]), doc, end + 1))
    return tests


def catalog(module: str | None = None) -> list[Case]:
    """Resolve suite owners, verify docs and reject empty or ambiguous public selectors."""
    cases: list[Case] = []
    keys: set[str] = set()
    paths: set[Path] = set()
    for spec in sorted((ROOT / "tests/catalog").glob("*.toml")):
        if module and spec.stem != module:
            continue
        data = tomllib.loads(spec.read_text(encoding="utf-8"))
        aliases = dict(data.get("aliases", {}))
        for file, owner in data["suites"].items():
            path = Path(file)
            if path in paths or not (ROOT / owner).exists():
                raise ValueError(
                    f"{spec.name}: duplicate suite or missing owner for {path}: {owner}"
                )
            paths.add(path)
            tests = rust_tests(path) if path.suffix == ".rs" else python_tests(path)
            if not tests:
                raise ValueError(f"{path}: suite selects zero tests")
            for selector, doc, line in tests:
                name = selector.split("::")[-1].split(".")[-1].removeprefix("test_")
                key = f"{spec.stem}.{aliases.pop(selector, name)}"
                if key in keys:
                    raise ValueError(
                        f"{spec.name}: duplicate selector {key}, add an explicit alias"
                    )
                keys.add(key)
                description, source = behavior(doc, f"{path}:{line}")
                cases.append(
                    Case(
                        key,
                        spec.stem,
                        path,
                        line,
                        Path(owner),
                        selector,
                        description,
                        source,
                    )
                )
        if aliases:
            raise ValueError(
                f"{spec.name}: aliases point to missing tests: {', '.join(aliases)}"
            )
    if not cases:
        raise ValueError(f"Unknown or empty test module: {module}")
    return cases
