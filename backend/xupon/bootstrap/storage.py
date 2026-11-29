"""Manage a local installation's SQLite database from the command line."""

import argparse
import json
import re
from pathlib import Path

from xupon.storage.configuration import audit, update
from xupon.storage.database import Database
from xupon.storage.lifecycle import installation_lock
from xupon.storage.migration import initialize


def link_speaker(database: Database, person: str, speaker: str) -> None:
    """Associate an existing household member with a configured ElevenLabs voice."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", speaker) or re.fullmatch(
        r"speaker_\d+", speaker
    ):
        raise ValueError("Invalid ElevenLabs Speaker Library ID")
    with database.transaction() as conn:
        if not conn.execute("SELECT 1 FROM people WHERE id=?", (person,)).fetchone():
            raise ValueError("Unknown household profile ID")
        other = conn.execute(
            "SELECT person_id FROM speaker_identities WHERE provider='elevenlabs' AND speaker_id=?",
            (speaker,),
        ).fetchone()
        if other and other[0] not in (None, person):
            raise ValueError("The voice is enrolled to another profile")
        conn.execute(
            """INSERT INTO speaker_identities VALUES ('elevenlabs',?,?,1)
            ON CONFLICT(provider,speaker_id) DO UPDATE SET person_id=excluded.person_id,enabled=1""",
            (speaker, person),
        )
        fields = update(conn, database, {"speakers": {"enabled": True}})
        audit(conn, fields + [("speakers", "speaker_identity")], "cli")


def main() -> None:
    """Migrate or update enrollment with the assistant stopped and report integrity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("migrate", help="Import local files and check SQLite integrity")
    speaker = commands.add_parser(
        "link-speaker", help="Link a person to an ElevenLabs Speaker Library ID"
    )
    speaker.add_argument("person")
    speaker.add_argument("speaker")
    args = parser.parse_args()
    database = Database(args.root)
    with installation_lock(database):
        initialize(database)
        if args.action == "link-speaker":
            link_speaker(database, args.person, args.speaker)
        with database.connect(readonly=True) as conn:
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
            foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
            if check != "ok" or foreign_keys:
                raise SystemExit("SQLite integrity check failed")
            counts = {
                name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                for name in (
                    "events",
                    "calendar_reminders",
                    "people",
                    "conversation_sessions",
                    "settings",
                )
            }
        print(
            json.dumps(
                {"database": str(database.path), "integrity": check, "counts": counts}
            )
        )


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        raise SystemExit("Stop the assistant before running this operation.") from None
