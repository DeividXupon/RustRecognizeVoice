"""Run one live probe per disposable process and publish allowlisted diagnostics."""

import asyncio
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Literal, cast

from livekit.catalog import ROOT, Probe
from livekit.checks import Outcome, classify


def environment(case: Probe, work: Path, source: Mapping[str, str]) -> dict[str, str]:
    """Pass only this probe's configuration. Never inherit the contributor's HOME or profiles."""
    env = {
        k: source[k]
        for k in ("PATH", "LANG", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE")
        if source.get(k)
    }
    for name in case.required:
        if not source.get(name, "").strip():
            raise FileNotFoundError(name)
        env[name] = source[name]
    for name in case.optional:
        if source.get(name, "").strip():
            env[name] = source[name]
    if "GOOGLE_APPLICATION_CREDENTIALS" in env:
        adc = (
            Path(env["GOOGLE_APPLICATION_CREDENTIALS"])
            .expanduser()
            .resolve(strict=True)
        )
        if not adc.is_file():
            raise FileNotFoundError("Google ADC file")
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(adc)
    config = work / "config"
    config.mkdir()
    for name in ("regional", "tts"):
        shutil.copyfile(ROOT / f"config/{name}.example.json", config / f"{name}.json")
    env.update(
        HOME=str(work),
        TMPDIR=str(work),
        PYTHONPATH=str(ROOT / "backend"),
        XUPON_ROOT=str(work),
        XUPON_RESOURCES=str(ROOT),
        XUPON_CONFIG_DIR=str(config),
    )
    return env


async def child(case: Probe) -> int:
    """Load one production adapter only after cwd, environment and credentials are isolated."""
    work = Path.cwd()
    if (
        work == ROOT
        or work != Path.home()
        or os.getenv("XUPON_CONFIG_DIR") != str(work / "config")
        or os.getenv("TMPDIR") != str(work)
    ):
        return Outcome.configuration
    task = asyncio.current_task()
    if task is not None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        module = importlib.import_module("livekit." + case.module)
        run = cast(Callable[[Probe], Awaitable[None]], getattr(module, case.function))
        await run(case)
        return Outcome.passed
    except asyncio.CancelledError:
        return Outcome.timeout
    except Exception as error:
        return classify(error)


def invoke(case: Probe) -> tuple[Outcome, str]:
    """Hide native/SDK streams and bound runtime, including graceful child cleanup."""
    with tempfile.TemporaryDirectory(prefix="xupon-live-") as directory:
        work = Path(directory)
        try:
            env = environment(case, work, os.environ)
        except OSError:
            return Outcome.configuration, "setup"
        with subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/live.py"), "worker", case.key],
            env=env,
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as process:
            try:
                code = process.wait(case.seconds)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(8)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                if isinstance(error, KeyboardInterrupt):
                    raise
                return Outcome.timeout, "probe"
            return (
                Outcome(code) if code in set(Outcome) else Outcome.internal
            ), "probe"


def record(
    rows: list[dict[str, object]],
    key: str,
    start: float,
    outcome: Outcome | Literal["skipped"],
    stage: str,
    command: str,
    *,
    missing: list[str] | None = None,
) -> None:
    """Record the result and any missing setting names without recording their values."""
    row: dict[str, object] = dict(
        case=key,
        outcome=outcome.name if isinstance(outcome, Outcome) else outcome,
        stage=stage,
        seconds=round(time.monotonic() - start, 3),
        reproduce=command,
    )
    if missing:
        row["missing"] = missing
    rows.append(row)
    print(f"{key}: {row['outcome']} ({row['seconds']}s)", flush=True)


def report(rows: list[dict[str, object]]) -> int:
    """Give concurrent runs separate artifacts and surface every unsuccessful required case."""
    directory = ROOT / "logs/tests/live" / uuid.uuid4().hex
    directory.mkdir(parents=True)
    path = directory / "summary.json"
    path.write_text(json.dumps({"cases": rows}, indent=2) + "\n")
    print(path.relative_to(ROOT))
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as out:
            for row in rows:
                line = f"- `{row['case']}` — {row['outcome']} ({row['seconds']} s)"
                if isinstance(missing := row.get("missing"), list):
                    line += " · missing " + ", ".join(f"`{name}`" for name in missing)
                print(line, file=out)
    return int(any(row["outcome"] not in ("passed", "skipped") for row in rows))
