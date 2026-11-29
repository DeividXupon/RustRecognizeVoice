#!/usr/bin/env python3
"""Check that Xupon's application code and separate processes keep their dependencies."""

import ast
import sys
import tomllib
from collections.abc import Iterator
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPLICATION_LAYERS = ("conversation", "features", "voice_interaction")
SHARED_BOOTSTRAP = ("xupon.bootstrap.protocol", "xupon.bootstrap.regional")
PROVIDER_MODULES = (
    "anthropic",
    "ddgs",
    "elevenlabs",
    "google",
    "grpc",
    "httpx",
    "openai",
    "requests",
    "urllib.request",
    "websockets",
)
RUST_PROCESSES = ("frontend", "native/audio-host")
DEPENDENCY_TABLES = ("dependencies", "build-dependencies", "dev-dependencies")


def under(name: str, prefix: str) -> bool:
    """Match a complete module prefix so similarly named packages remain independent."""
    return name == prefix or name.startswith(f"{prefix}.")


def imports(tree: ast.AST, package: str) -> Iterator[tuple[int, str]]:
    """Resolve static imports, including relative imports, aliases and local imports."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"


def check_backend(root: Path) -> list[str]:
    """Enforce provider injection in application layers and capability/provider adapter paths."""
    backend = root / "backend/xupon"
    issues = []
    for layer in APPLICATION_LAYERS:
        for path in sorted((backend / layer).rglob("*.py")):
            package = ".".join(("xupon", *path.parent.relative_to(backend).parts))
            relative = path.relative_to(root)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
            try:
                for line, name in imports(tree, package):
                    composition = under(name, "xupon.bootstrap") and not any(
                        under(name, shared) for shared in SHARED_BOOTSTRAP
                    )
                    external = any(under(name, vendor) for vendor in PROVIDER_MODULES)
                    if composition or under(name, "xupon.adapters") or external:
                        issues.append(
                            f"{relative}:{line} imports {name}. "
                            "Depend on a feature contract and inject the provider in bootstrap."
                        )
            except ImportError as error:
                issues.append(f"{relative}: {error}")
    adapters = backend / "adapters"
    for path in sorted(adapters.rglob("*.py")):
        if path.name != "__init__.py" and len(path.relative_to(adapters).parts) < 3:
            issues.append(
                f"{path.relative_to(root)}: place implementations under adapters/<capability>/<provider>/"
            )
    return issues


def cargo_dependencies(
    manifest: dict[str, object],
) -> Iterator[tuple[str, dict[str, object]]]:
    """Read normal, build and test dependencies, including target-specific declarations."""
    scopes = [manifest]
    targets = manifest.get("target")
    if isinstance(targets, dict):
        scopes.extend(table for table in targets.values() if isinstance(table, dict))
    for scope in scopes:
        for kind in DEPENDENCY_TABLES:
            dependencies = scope.get(kind)
            if isinstance(dependencies, dict):
                for name, spec in dependencies.items():
                    if isinstance(spec, dict):
                        yield name, spec


def check_processes(root: Path) -> list[str]:
    """Keep the terminal and audio host communicating through IPC instead of path dependencies."""
    workspace = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    issues = []
    for package in RUST_PROCESSES:
        manifest = root / package / "Cargo.toml"
        document = tomllib.loads(manifest.read_text(encoding="utf-8"))
        local_workspace = document.get("workspace")
        workspace_root = manifest.parent if local_workspace is not None else root
        settings = (
            local_workspace
            if local_workspace is not None
            else workspace.get("workspace")
        )
        shared = settings.get("dependencies") if isinstance(settings, dict) else None
        for name, spec in cargo_dependencies(document):
            inherited = spec.get("workspace") is True
            selected = (
                shared.get(name) if inherited and isinstance(shared, dict) else spec
            )
            path = selected.get("path") if isinstance(selected, dict) else None
            if not isinstance(path, str):
                continue
            base = workspace_root if inherited else manifest.parent
            dependency = (base / path).resolve()
            if any(
                dependency.is_relative_to((root / other).resolve())
                for other in RUST_PROCESSES
                if other != package
            ):
                issues.append(
                    f"{manifest.relative_to(root)} declares {name} as a path dependency on another Xupon process. "
                    "Use the existing IPC contracts between processes."
                )
    return issues


def main() -> int:
    """Print violations with their source location and fail the commit on any violation."""
    issues = check_backend(ROOT) + check_processes(ROOT)
    if issues:
        print("\n".join(issues), file=sys.stderr)
        return 1
    print(
        "Architecture checks passed (provider dependencies, adapter layout and process boundaries)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
