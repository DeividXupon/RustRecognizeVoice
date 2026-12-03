"""Query bounded views of the assistant's SQLite diagnostics."""

from __future__ import annotations

import base64
import json
import math
import time
from collections.abc import Mapping
from typing import cast

from xupon.storage.database import Database
from xupon.storage.request_activity import request_details, request_event_payload

TIMELINE = """
SELECT started_at AS at,'run' AS kind,id, id AS run_id,NULL AS turn_id,
       mode AS component,outcome AS status,version AS detail,NULL AS duration_ms
FROM assistant_runs
UNION ALL
SELECT started_at,'turn',id,run_id,id,trigger,outcome,NULL,response_latency_ms FROM turn_metrics
UNION ALL
SELECT occurred_at,'log',id,run_id,turn_id,component,severity,code,NULL FROM runtime_logs
UNION ALL
SELECT occurred_at,'provider',id,run_id,turn_id,provider,outcome,capability,duration_ms FROM provider_calls
UNION ALL
SELECT occurred_at,'tool',id,run_id,turn_id,tool,outcome,error_code,duration_ms FROM tool_executions
UNION ALL
SELECT occurred_at,'wake',id,run_id,turn_id,detector,
       CASE recognized WHEN 1 THEN 'recognized' WHEN 0 THEN 'no_speech' ELSE 'pending' END,
       NULL,NULL FROM wake_events
UNION ALL
SELECT occurred_at,'device',id,run_id,NULL,direction,state,device,downtime_ms FROM audio_device_events
UNION ALL
SELECT saved_at,'settings',CAST(id AS TEXT),NULL,NULL,origin,state,NULL,NULL FROM settings_revisions
"""
KINDS = ("run", "turn", "log", "provider", "tool", "wake", "device", "settings")


def page_size(filters: Mapping[str, str]) -> int:
    """Use a page of at most a hundred records for each local browser request."""
    limit = int(filters.get("limit", "40"))
    if not 1 <= limit <= 100:
        raise ValueError("Invalid page size")
    return limit


def _cursor(value: str) -> tuple[float, str, str]:
    """Decode the last item in a stable reverse chronological page."""
    if len(value) > 512:
        raise ValueError("Invalid cursor")
    row = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
    if not isinstance(row, list) or len(row) != 3 or type(row[0]) not in (int, float):
        raise ValueError("Invalid cursor")
    if (
        not math.isfinite(row[0])
        or row[1] not in KINDS
        or not isinstance(row[2], str)
        or len(row[2]) > 160
    ):
        raise ValueError("Invalid cursor")
    return row[0], row[1], row[2]


def activity(database: Database, filters: Mapping[str, str]) -> dict[str, object]:
    """Return a filtered page ordered by time, category and identifier, with an opaque cursor."""
    limit = page_size(filters)
    days = int(filters.get("days", "7"))
    if days not in (1, 7, 30):
        raise ValueError("Invalid activity period")
    where = ["at>=?"]
    parameters: list[object] = [time.time() - days * 86400]
    for key in ("kind", "component", "status", "run_id", "turn_id"):
        value = filters.get(key, "")
        if value:
            if len(value) > 160 or (key == "kind" and value not in KINDS):
                raise ValueError("Invalid activity filter")
            where.append(f"{key}=? COLLATE NOCASE")
            parameters.append(value)
    hide_generic_logs = filters.get("hide_generic_logs", "0")
    if hide_generic_logs not in ("0", "1"):
        raise ValueError("Invalid generic log filter")
    if hide_generic_logs == "1":
        where.append(
            """NOT (kind='log' AND (
                (status='warning' AND detail IN ('worker_stderr','audio_host_stderr','worker_notice'))
                OR (status='info' AND detail IN ('worker_started','worker_ready','worker_stopped'))
            ))"""
        )
    if cursor := filters.get("cursor"):
        where.append("(at,kind,id)<(?,?,?)")
        parameters.extend(_cursor(cursor))
    term = " AND ".join(where)
    with database.connect(readonly=True) as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                f"SELECT * FROM ({TIMELINE}) WHERE {term} ORDER BY at DESC,kind DESC,id DESC LIMIT ?",
                (*parameters, limit + 1),
            )
        ]
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps([last["at"], last["kind"], last["id"]]).encode()
            )
            .decode()
            .rstrip("=")
        )
    return {"items": rows[:limit], "next_cursor": next_cursor}


def overview(database: Database) -> dict[str, object]:
    """Aggregate the last day of observations and expose the most recent run and services."""
    since = time.time() - 86400
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        last_run = conn.execute(
            """SELECT id,launch_id,mode,version,started_at,heartbeat_at,finished_at,outcome
            FROM assistant_runs ORDER BY started_at DESC LIMIT 1"""
        ).fetchone()
        stats = conn.execute(
            """SELECT (SELECT count(*) FROM turn_metrics WHERE started_at>=?) AS turns,
            (SELECT count(*) FROM wake_events WHERE occurred_at>=?) AS wakes,
            (SELECT count(*) FROM wake_events WHERE occurred_at>=? AND recognized=0) AS empty_wakes,
            (SELECT count(*) FROM runtime_logs WHERE occurred_at>=? AND severity='error') AS errors,
            (SELECT count(*) FROM assistant_runs WHERE started_at>=? AND id<>launch_id) AS restarts""",
            (since, since, since, since, since),
        ).fetchone()
        times = [
            row[0]
            for row in conn.execute(
                """SELECT response_latency_ms FROM turn_metrics WHERE started_at>=? AND response_latency_ms IS NOT NULL
            ORDER BY started_at DESC LIMIT 2000""",
                (since,),
            )
        ]
        times.sort()
        services = [
            dict(row)
            for row in conn.execute(
                """SELECT provider,capability,model,occurred_at,outcome,duration_ms,error_code FROM (
                SELECT *,row_number() OVER (PARTITION BY provider,capability ORDER BY occurred_at DESC,id DESC) AS rank
                FROM provider_calls WHERE occurred_at>=?
            ) WHERE rank=1 ORDER BY occurred_at DESC LIMIT 25""",
                (since,),
            )
        ]
        errors = [
            dict(row)
            for row in conn.execute(
                """SELECT occurred_at,component,code,message,turn_id FROM runtime_logs
            WHERE severity='error' AND occurred_at>=? ORDER BY occurred_at DESC LIMIT 8""",
                (since,),
            )
        ]
    return {
        "run": dict(last_run) if last_run else None,
        "stats": dict(stats),
        "p50_ms": times[math.ceil(0.5 * len(times)) - 1] if times else None,
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
        "services": services,
        "errors": errors,
    }


def turn_details(database: Database, ident: str) -> dict[str, object] | None:
    """Read measurements, calls and any still-visible evidence for the selected turn."""
    if not ident or len(ident) > 160:
        raise ValueError("Invalid turn ID")
    with database.connect(readonly=True) as conn:
        conn.execute("BEGIN")
        record = conn.execute(
            "SELECT * FROM turn_metrics WHERE id=?", (ident,)
        ).fetchone()
        if record is None:
            return None
        turn = dict(record)
        turn["marks_ms"] = json.loads(turn["marks_ms"])
        run = turn["run_id"]

        def rows(table: str, columns: str) -> list[dict[str, object]]:
            """Read only projected diagnostic fields from an internal relation."""
            return [
                dict(row)
                for row in conn.execute(
                    f"SELECT {columns} FROM {table} WHERE run_id=? AND turn_id=? ORDER BY occurred_at,id LIMIT 200",
                    (run, ident),
                )
            ]

        providers = rows(
            "provider_calls",
            "id,occurred_at,provider,capability,model,duration_ms,outcome,error_code,usage,diagnostics",
        )
        for call in providers:
            call["usage"] = (
                json.loads(cast(str, call["usage"])) if call["usage"] else None
            )
            call["diagnostics"] = (
                json.loads(cast(str, call["diagnostics"]))
                if call["diagnostics"]
                else None
            )
        tools = rows(
            "tool_executions", "id,occurred_at,tool,step,duration_ms,outcome,error_code"
        )
        logs = rows("runtime_logs", "id,occurred_at,component,severity,code,message")
        wakes = rows("wake_events", "detector,score,threshold,recognized,occurred_at")
        routing_trace = [
            {**dict(row), "routes": json.loads(row["routes"])}
            for row in conn.execute(
                "SELECT id,occurred_at,stage,routes,tool FROM routing_trace WHERE turn_id=? ORDER BY id LIMIT 200",
                (ident,),
            )
        ]
        request = request_details(conn, ident)
        sources = [
            dict(row)
            for row in conn.execute(
                """SELECT w.title,w.url,w.search_position FROM web_search_sources w
                JOIN conversation_turns t ON t.id=w.turn_id JOIN conversation_sessions s ON s.id=t.session_id
                WHERE t.metrics_id=? AND s.expires_at>? ORDER BY w.search_position,w.position LIMIT 100""",
                (ident, time.time()),
            )
        ]
    return {
        "turn": turn,
        "providers": providers,
        "tools": tools,
        "logs": logs,
        "wake": wakes,
        "sources": sources,
        "routing_trace": routing_trace,
        "request": request,
    }


def turn_request_payload(
    database: Database, turn_id: str, event_id: int
) -> dict[str, object]:
    """Return one protected checkpoint for a host-local dashboard request."""
    if not turn_id or len(turn_id) > 160 or not 1 <= event_id < (1 << 63):
        raise ValueError("Invalid turn or checkpoint ID")
    with database.connect(readonly=True) as conn:
        return {"payload": request_event_payload(conn, turn_id, event_id)}
