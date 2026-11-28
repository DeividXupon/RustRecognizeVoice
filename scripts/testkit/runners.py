"""Run selected Python and Rust cases with each language's native test runner."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from testkit.catalog import FRONTEND, ROOT, Case, rust_target
from testkit.results import Outcome, report_dir, summary


def cargo_executables(manifest: str, *, tests: bool) -> dict[Path, Path]:
    """Map Cargo target sources to their binaries, including separate integration harnesses."""
    args = ["test", "--no-run"] if tests else ["build", "--bin", "xupon"]
    command = [
        "cargo",
        *args,
        "--locked",
        "--manifest-path",
        manifest,
        "--message-format=json-render-diagnostics",
    ]
    result = subprocess.run(
        command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True
    )
    programs: dict[Path, Path] = {}
    for record in map(json.loads, result.stdout.splitlines()):
        if (
            record.get("reason") == "compiler-artifact"
            and record.get("executable")
            and record["profile"]["test"] == tests
        ):
            source = Path(record["target"]["src_path"]).relative_to(ROOT)
            programs[source] = Path(record["executable"])
    if not programs:
        raise ValueError(
            f"No {'test ' if tests else ''}executable built for {manifest}"
        )
    return programs


def rust_inventory(binary: Path) -> set[str]:
    """Read exact runtime names; libtest itself accepts zero matches as a success."""
    output = subprocess.check_output([binary, "--list"], text=True)
    return {
        line.removesuffix(": test")
        for line in output.splitlines()
        if line.endswith(": test")
    }


def run_rust(cases: list[Case], dest: Path, *, verify_all: bool) -> int:
    """Build once per crate, verify name resolution and preserve output from failing cases."""
    manifest = (
        "native/audio-host/Cargo.toml"
        if cases[0].kind == "native"
        else "frontend/Cargo.toml"
    )
    programs = cargo_executables(manifest, tests=True)
    runtime = {
        (source, name)
        for source, binary in programs.items()
        for name in rust_inventory(binary)
    }
    expected = {(rust_target(case.path), case.selector) for case in cases}
    missing = (runtime ^ expected) if verify_all else (expected - runtime)
    if missing:
        raise ValueError(f"{manifest}: catalog differs from libtest: {sorted(missing)}")
    rows: list[Outcome] = []
    started = time.monotonic()
    for case in cases:
        before = time.monotonic()
        location = dest / case.key
        result = subprocess.run(
            [programs[rust_target(case.path)], "--exact", case.selector],
            cwd=ROOT / Path(manifest).parent,
            env={**os.environ, "XUPON_TEST_REPORT": str(location)},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        status = (
            "failed"
            if result.returncode or "running 1 test" not in result.stdout
            else ("skipped" if "1 ignored;" in result.stdout else "passed")
        )
        rows.append(
            Outcome(
                test=case.selector,
                status=status,
                duration_s=round(time.monotonic() - before, 4),
                command=case.command,
            )
        )
        if status == "failed":
            location.mkdir(exist_ok=True)
            (location / "rust.log").write_text(result.stdout, encoding="utf-8")
            print(f"{case.command}\n{result.stdout}", file=sys.stderr)
    summary(dest / "summary.json", rows, time.monotonic() - started)
    print(f"{len(rows)} Rust cases. Report: {dest}")
    return int(any(row["status"] == "failed" for row in rows))


def execute(cases: list[Case], *, verify_all: bool = False) -> int:
    """Run all selected boundaries even when an earlier test group reports a failure."""
    if not cases:
        raise ValueError("Selection matched zero tests")
    run = report_dir()
    failed = 0
    for kind in ("python", "frontend", "native", "e2e"):
        group = [case for case in cases if case.kind == kind]
        if not group:
            continue
        dest = run / kind
        dest.mkdir()
        if kind in {"frontend", "native"}:
            failed |= run_rust(group, dest, verify_all=verify_all)
        else:
            commands = {case.selector: case.command for case in group}
            (dest / "selection.json").write_text(
                json.dumps(commands, indent=2), encoding="utf-8"
            )
            env = {**os.environ, "XUPON_TEST_REPORT": str(dest)}
            if verify_all:
                env["XUPON_VERIFY_DISCOVERY"] = "1"
            if kind == "e2e":
                programs = cargo_executables("frontend/Cargo.toml", tests=False)
                env["XUPON_TEST_BINARY"] = str(programs[FRONTEND / "src/main.rs"])
            result = subprocess.run(
                [sys.executable, "scripts/test-backend.py", *commands],
                env=env,
                cwd=ROOT,
            )
            failed |= int(result.returncode != 0)
    return failed
