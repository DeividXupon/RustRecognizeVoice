"""Keep voice-process diagnostics and the installation lease independent of the microphone."""

import errno
import json
import sqlite3
import sys
import time
from pathlib import Path

from xupon.bootstrap.cli import audio_pipeline, parse_args
from xupon.bootstrap.regional import regional
from xupon.storage.database import Database, activate
from xupon.storage.lifecycle import (
    InstallationInUse,
    begin_run,
    collect_expired,
    installation_lock,
    notify,
)
from xupon.storage.migration import UnsupportedSchema, initialize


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


def startup_failure(error: Exception) -> dict[str, object]:
    """Report actionable startup failures without passing private exception text to the UI."""
    if isinstance(error, UnsupportedSchema):
        return {
            "error": "unsupported_schema",
            "found": error.found,
            "supported": error.supported,
        }
    if isinstance(error, InstallationInUse):
        return {"error": "installation_in_use"}
    if isinstance(error, PermissionError):
        return {"error": "permission_denied"}
    if isinstance(error, ValueError):
        return {"error": "invalid_data"}
    if isinstance(error, OSError) and error.errno is not None:
        detail = errno.errorcode.get(error.errno, str(error.errno))
    else:
        detail = getattr(error, "sqlite_errorname", type(error).__name__)
    return {"error": "storage_unavailable", "detail": detail}


def main() -> None:
    """Serve the terminal's private supervisor pipe for one voice worker."""
    if len(sys.argv) < 4:
        raise SystemExit(2)
    database = Database(Path.cwd())
    try:
        ident, launch, version = sys.argv[1:4]
        supervise(
            database, ident, launch, version, audio_pipeline(parse_args(sys.argv[4:]))
        )
    except (ValueError, RuntimeError, sqlite3.Error, OSError) as error:
        print(json.dumps(startup_failure(error)), flush=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
