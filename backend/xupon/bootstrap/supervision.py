"""Keep voice-process diagnostics and the installation lease independent of the microphone."""

import json
import sqlite3
import sys
import time
from pathlib import Path

from xupon.bootstrap.regional import regional
from xupon.storage.database import Database, activate
from xupon.storage.lifecycle import (
    begin_run,
    collect_expired,
    installation_lock,
    notify,
)
from xupon.storage.migration import initialize


def supervise(
    database: Database, ident: str, launch: str, version: str, mode: str
) -> None:
    """Publish initial languages, then persist supervisor events until the parent exits."""
    with installation_lock(database):
        initialize(database)
        # Keep WAL open across the worker's short-lived connections without holding a read snapshot.
        with database.connect(readonly=True) as anchor:
            anchor.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            activate(database)
            collect_expired(database)
            begin_run(database, ident, launch, version, mode)
            try:
                preferences = regional()
                print(
                    json.dumps(
                        {
                            "ui_language": preferences.ui_language,
                            "speech_language": preferences.speech_language,
                        }
                    ),
                    flush=True,
                )
                next_cleanup = time.monotonic() + 3600
                for line in sys.stdin:
                    event = line.strip()
                    try:
                        notify(database, ident, event)
                        if event == "heartbeat" and time.monotonic() >= next_cleanup:
                            collect_expired(database)
                            next_cleanup = time.monotonic() + 3600
                    except (sqlite3.Error, OSError):
                        # Stderr is private and the runtime can continue after a transient disk failure.
                        continue
            finally:
                notify(database, ident, "failed")


def main() -> None:
    """Serve the terminal's private supervisor pipe for one voice worker."""
    if len(sys.argv) != 5:
        raise SystemExit(2)
    database = Database(Path.cwd())
    try:
        supervise(database, *sys.argv[1:5])
    except (ValueError, RuntimeError, sqlite3.Error, OSError):
        print(json.dumps({"error": "storage_unavailable"}), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
