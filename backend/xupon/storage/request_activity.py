"""Read request metadata and retrieve individual payloads for the local dashboard."""

import json
import sqlite3
import time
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
        {**dict(event), "has_payload": bool(event["has_payload"])}
        for event in conn.execute(
            """SELECT e.id,e.occurred_at,e.iteration,e.stage,e.status,e.duration_ms,
                      e.decision,e.tool,e.outcome,e.retry_count,
                      e.payload IS NOT NULL AND COALESCE(s.expires_at,r.content_expires_at)>? AS has_payload
            FROM request_events e JOIN requests r ON r.id=e.request_id
            LEFT JOIN conversation_sessions s ON s.id=r.session_id
            WHERE e.request_id=? ORDER BY e.id LIMIT 200""",
            (time.time(), request_id),
        )
    ]
    return {**dict(record), "usage": dict(usage), "events": events}


def request_event_payload(
    conn: sqlite3.Connection, metrics_id: str, event_id: int
) -> object:
    """Read one already protected payload linked to the selected turn while its content is active."""
    row = conn.execute(
        """SELECT e.payload FROM request_turns t JOIN requests r ON r.id=t.request_id
        JOIN request_events e ON e.request_id=r.id
        LEFT JOIN conversation_sessions s ON s.id=r.session_id
        WHERE t.metrics_id=? AND e.id=? AND COALESCE(s.expires_at,r.content_expires_at)>?""",
        (metrics_id, event_id, time.time()),
    ).fetchone()
    return json.loads(row[0]) if row is not None and row[0] is not None else None
