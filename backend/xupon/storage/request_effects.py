"""Settle durable dispatch reservations independently of model retries."""

import sqlite3
from typing import cast

from xupon.storage.database import Database

_OUTCOMES = frozenset({"committed", "failed", "released", "uncertain"})


def commit_reserved_effect(
    conn: sqlite3.Connection, request_id: str, effect_key: str
) -> None:
    """Record commitment in the same transaction as a calendar edit."""
    row = conn.execute(
        """UPDATE request_events SET outcome='committed' WHERE request_id=? AND effect_key=?
        AND outcome='running' AND EXISTS
        (SELECT 1 FROM requests WHERE id=? AND status='executing')""",
        (request_id, effect_key, request_id),
    )
    if row.rowcount != 1:
        raise sqlite3.IntegrityError("No live request effect reservation")


def mark_uncertain(conn: sqlite3.Connection, request_id: str) -> None:
    """Seal unresolved effects when a request ends without their acknowledgement."""
    conn.execute(
        """UPDATE request_events SET outcome='uncertain'
        WHERE request_id=? AND effect_key IS NOT NULL AND outcome='running'""",
        (request_id,),
    )


def settle_effect(
    database: Database, request_id: str, effect_key: str, outcome: str
) -> None:
    """Close the running reservation while preserving an atomic commit receipt."""
    if outcome not in _OUTCOMES:
        raise ValueError("Unrecognized effect receipt outcome")
    with database.transaction() as conn:
        conn.execute(
            """UPDATE request_events SET outcome=?
            WHERE request_id=? AND effect_key=? AND outcome='running'""",
            (outcome, request_id, effect_key),
        )


def release_unacknowledged_claim(
    database: Database, request_id: str, effect_key: str, claimed: bool
) -> None:
    """Release a reservation whose cancelled caller could never have dispatched it."""
    if claimed:
        settle_effect(database, request_id, effect_key, "released")


def read_effect(database: Database, request_id: str, effect_key: str) -> str | None:
    """Read the most recent receipt for a single authorized effect."""
    with database.connect(readonly=True) as conn:
        row = conn.execute(
            """SELECT outcome FROM request_events WHERE request_id=? AND effect_key=?
            ORDER BY id DESC LIMIT 1""",
            (request_id, effect_key),
        ).fetchone()
    return cast(str | None, row["outcome"]) if row is not None else None
