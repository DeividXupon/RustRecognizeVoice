#!/usr/bin/env python3
"""Install the pinned SearXNG dependency beside the Xupon worker environment."""

import argparse
import fcntl
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT / "backend"))

from xupon.adapters.research.searxng.upstream import (  # noqa: E402
    SOURCE_REVISION,
    SOURCE_URL,
    WORKER,
    child_environment,
    managed_directory,
)
from xupon.features.research.settings import external_searxng_url  # noqa: E402
from xupon.storage.configuration import profile, read_object  # noqa: E402
from xupon.storage.database import Database, activate  # noqa: E402


def selected(root: Path) -> bool:
    """Detect a configuration that enables the project-managed search on startup."""
    database = Database(root)
    config = None
    if database.path.is_file():
        activate(database)
        try:
            config = profile("research")
        except sqlite3.Error:
            pass
        finally:
            activate(None)
    if config is None:
        config = read_object(root / "config/research.json", optional=True)
    engines = config.get("engines", ["ddgs", "searxng"])
    return (
        config.get("enabled") is True
        and isinstance(engines, list)
        and "searxng" in engines
        and external_searxng_url(config.get("searxng_url")) is None
    )


def install(root: Path) -> None:
    """Publish readiness only after the pinned source and its dependencies are installed."""
    directory = managed_directory(root)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    source = directory / "source"
    python = directory / "venv/bin/python"
    ready = directory / "ready"
    with (directory / "setup.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (
            ready.is_file()
            and python.is_file()
            and (source / "searx/webapp.py").is_file()
        ):
            return
        ready.unlink(missing_ok=True)
        if not (source / ".git").is_dir():
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--quiet",
                    "--depth=1",
                    "--no-checkout",
                    SOURCE_URL,
                    str(source),
                ],
                check=True,
            )
        subprocess.run(
            [
                "git",
                "-C",
                str(source),
                "fetch",
                "--quiet",
                "--depth=1",
                "origin",
                SOURCE_REVISION,
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(source), "checkout", "--quiet", "--detach", "FETCH_HEAD"],
            check=True,
        )
        if not python.is_file():
            subprocess.run(
                [sys.executable, "-m", "venv", str(directory / "venv")], check=True
            )
        subprocess.run(
            [str(python), "-m", "pip", "install", "-r", "requirements.txt"],
            cwd=source,
            check=True,
        )
        with TemporaryDirectory(prefix="xupon-searxng-check-") as folder:
            subprocess.run(
                [str(python), str(WORKER)],
                cwd=source,
                env=child_environment(directory, Path(folder)),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                check=True,
            )
        ready.touch(mode=0o600)


def main() -> None:
    """Use the normal installation root, with a conditional path for the launcher."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--if-enabled", action="store_true")
    args = parser.parse_args()
    root = Path(os.environ.get("XUPON_ROOT") or CHECKOUT)
    if not args.if_enabled or selected(root):
        install(root)


if __name__ == "__main__":
    main()
