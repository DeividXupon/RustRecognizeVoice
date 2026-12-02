"""Expose request diagnostics without sharing conversation payloads."""

import json
import sqlite3
from collections import Counter


def request_details(
    conn: sqlite3.Connection, metrics_id: str
) -> dict[str, object] | None:
    """Project the request's lifecycle, safe stage markers and measured token counts."""
    record = conn.execute(
        """SELECT r.id,r.status,r.max_replans,r.replan_count,
        r.started_at,r.updated_at,r.finished_at
        FROM request_turns t JOIN requests r ON r.id=t.request_id WHERE t.metrics_id=?""",
        (metrics_id,),
    ).fetchone()
    if record is None:
        return None
    request_id = record["id"]
    usage: Counter[str] = Counter()
    for row in conn.execute(
        """SELECT p.usage FROM request_turns t JOIN turn_metrics m ON m.id=t.metrics_id
        JOIN provider_calls p ON p.run_id=m.run_id AND p.turn_id=m.id
        WHERE t.request_id=? AND p.usage IS NOT NULL""",
        (request_id,),
    ):
        detail = json.loads(row["usage"])
        if isinstance(detail, dict):
            usage.update(
                {
                    key: value
                    for key, value in detail.items()
                    if isinstance(key, str)
                    and key.endswith("TokenCount")
                    and type(value) is int
                    and value >= 0
                }
            )
    events = [
        dict(event)
        for event in conn.execute(
            """SELECT id,occurred_at,iteration,stage,status,duration_ms,decision,tool,outcome,retry_count
            FROM request_events WHERE request_id=? ORDER BY id LIMIT 200""",
            (request_id,),
        )
    ]
    return {**dict(record), "usage": dict(usage), "events": events}
