"""Prepare permitted tool calls and expose outcomes independently of reply writing."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypeAlias
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message, regional
from xupon.conversation.ports import AnswerError
from xupon.conversation.routing.catalogue import (
    START_REGISTRATION,
    tools_for,
    validate_call,
)
from xupon.conversation.routing.contracts import RoutingError, ToolSpec
from xupon.conversation.routing.steps import LocalTool, available
from xupon.conversation.tool_execution import execute_call
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.calendar.events import (
    CalendarError,
    fold,
    validate_arguments as validate_calendar,
)
from xupon.features.calendar.records import CalendarCommit, CalendarResult
from xupon.features.people.profiles import PeopleError
from xupon.features.people.registration import NAME
from xupon.features.people.workflow import (
    AUTHOR_FUNCTION,
    NOTIFICATION_FUNCTION,
    PeopleTurn,
)
from xupon.features.research.errors import ResearchNoEvidence
from xupon.features.research.query import SearchQuery, prepare_search
from xupon.features.weather.forecast import (
    WeatherError,
    forecast_evidence,
    validate_arguments as validate_forecast,
)
from xupon.storage.provider_details import failure_response
from xupon.storage.telemetry import in_step

ToolEffect: TypeAlias = Literal["read", "mutation", "destructive", "control"]
ToolStatus: TypeAlias = Literal[
    "success", "empty", "failed", "uncertain", "clarify", "partial"
]
_EFFECTS: dict[str, dict[str, ToolEffect]] = {
    "calendario": {
        "consultar": "read",
        "criar": "mutation",
        "criar_lote": "mutation",
        "remover": "destructive",
        "remover_todos": "destructive",
    },
    NOTIFICATION_FUNCTION: {
        "mostrar_configuracao": "read",
        "confirmar_recebimento": "mutation",
        "reenviar_teste": "mutation",
    },
}
_READ_TOOLS = {"consultar_web", "consultar_clima"}
_CONTROL_TOOLS = {AUTHOR_FUNCTION, START_REGISTRATION}
_CALENDAR_OUTCOME_FIELDS = {
    "status",
    "selected_date",
    "scope",
    "warning",
    "affected_event",
    "candidates",
    "created_count",
    "existing_count",
    "removed_count",
    "protected_count",
}
_CALENDAR_EVENT_FIELDS = {"id", "date", "time", "title", "description"}


@dataclass(frozen=True, slots=True)
class PreparedTool:
    """A schema-checked call with a stable identity and code-owned effect metadata."""

    call: ToolCall
    effect: ToolEffect
    confirmation_required: bool
    operation_key: str
    search_query: SearchQuery | None = None


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """One explicit terminal tool result and optional deterministic spoken receipt."""

    status: ToolStatus
    data: dict[str, object] = field(default_factory=dict)
    receipt: str = ""
    error_code: str = ""
    retryable: bool = False


def available_tools(
    services: ToolServices,
    people: bool,
    extensions: Sequence[ToolSpec] = (),
    *,
    pending_identity: bool = False,
) -> tuple[ToolSpec, ...]:
    """Enumerate installed tools and admit the author helper only for a pending identity prompt."""
    return (
        *(
            tool
            for path in available(services, people, {})
            for tool in tools_for(path)
            if tool.name != AUTHOR_FUNCTION or pending_identity and services.calendar
        ),
        *extensions,
    )


def tool_metadata(spec: ToolSpec) -> dict[str, object]:
    """Describe effects for the policy model using the same rules used at execution."""
    if spec.name in _EFFECTS:
        return {
            "effects_by_action": dict(_EFFECTS[spec.name]),
            "confirmation_required": False,
        }
    if spec.name in _READ_TOOLS:
        return {"effect": "read", "confirmation_required": False}
    if spec.name in _CONTROL_TOOLS:
        return {"effect": "control", "confirmation_required": False}
    return {"effect": "mutation", "confirmation_required": True}


def domain_context(specs: Sequence[ToolSpec]) -> dict[str, object]:
    """Expose the local clock and whether an installation forecast default exists."""
    names = {tool.name for tool in specs}
    settings = regional()
    result: dict[str, object] = {}
    if names & {"calendario", "consultar_clima", "consultar_web"}:
        now = datetime.now(ZoneInfo(settings.timezone))
        result.update(timezone=settings.timezone, local_date=now.date().isoformat())
    if "consultar_clima" in names:
        result.update(has_weather_location=bool(settings.weather_location))
    if "calendario" in names and settings.holiday_region:
        result["holiday_region"] = settings.holiday_region
    return result


def _operation_identity(name: str, arguments: dict[str, object]) -> object:
    """Fingerprint the same normalized calendar target even when its view arguments change."""
    if name != "calendario":
        return arguments
    action = arguments["acao"]
    if action == "remover_todos":
        scope = arguments["escopo"]
        day = str(arguments["data"])
        return (
            action,
            scope,
            day[:7] if scope == "mes" else day if scope == "dia" else "",
        )
    if action == "remover":
        if arguments["id"]:
            return action, arguments["id"]
        return {**arguments, "titulo": fold(str(arguments["titulo"]))}
    return arguments


def prepare_tool(
    call: ToolCall,
    specs: Sequence[ToolSpec],
    *,
    original: str,
    resolved: str = "",
) -> PreparedTool:
    """Validate advertised arguments and normalize them before any permission or duplicate check."""
    validate_call(call, specs)
    args = call.arguments.copy()
    effect: ToolEffect = "mutation"
    search = None
    confirmation = call.name not in _READ_TOOLS | _CONTROL_TOOLS | _EFFECTS.keys()
    try:
        if call.name == "calendario":
            args = dict(validate_calendar(args))
        if call.name in _EFFECTS:
            effect = _EFFECTS[call.name][str(args["acao"])]
        elif call.name in _CONTROL_TOOLS:
            effect = "control"
        elif call.name in _READ_TOOLS:
            effect = "read"
            if call.name == "consultar_clima":
                city, country, offset = validate_forecast(args)
                args = {
                    "local": city,
                    "pais": country,
                    "dias_a_frente": offset,
                }
            else:
                search = prepare_search(args, utterance=f"{original}\n{resolved}")
                args = {"consulta": search.text}
        key_data = json.dumps(
            (call.name, _operation_identity(call.name, args)),
            sort_keys=True,
            allow_nan=False,
        )
    except (CalendarError, WeatherError, ValueError, TypeError, KeyError) as error:
        raise RoutingError("Invalid tool arguments") from error
    return PreparedTool(
        ToolCall(call.name, args, call.identifier),
        effect,
        confirmation,
        hashlib.sha256(key_data.encode()).hexdigest(),
        search,
    )


def _check_active(active: Callable[[], bool]) -> None:
    """Fence stale request generations at tool and worker publication boundaries."""
    if not active():
        raise asyncio.CancelledError


def _retryable(error: Exception) -> bool:
    """Recognize transient transports without retrying validation or function failures."""
    response = failure_response(error) or {}
    if response.get("http_status") in (408, 502, 503, 504) or response.get(
        "reason"
    ) in (
        "timeout",
        "connection_error",
    ):
        return True
    cause: BaseException | None = error
    for _ in range(4):
        if isinstance(cause, (ConnectionError, TimeoutError)):
            return True
        cause = cause.__cause__ if cause is not None else None
    return False


def _notification_evidence(panel: dict[str, object]) -> dict[str, object]:
    """Expose delivery and subscription state without the private panel topic or identity."""
    people = panel.get("people")
    return {
        "subscriptions": [
            {
                key: person[key]
                for key in ("status", "test_status", "can_confirm")
                if key in person
            }
            for person in (people if isinstance(people, list) else [])
            if isinstance(person, dict)
        ]
    }


def _calendar_evidence(panel: dict[str, object]) -> dict[str, object]:
    """Keep calendar outcomes scoped to the operation and requested time window."""
    data = {name: panel[name] for name in _CALENDAR_OUTCOME_FIELDS if name in panel}
    for field_name in ("affected_event", "candidates"):
        if isinstance(entry := data.get(field_name), dict):
            data[field_name] = {
                key: entry[key] for key in _CALENDAR_EVENT_FIELDS if key in entry
            }
        elif isinstance(entry, list):
            data[field_name] = [
                {key: row[key] for key in _CALENDAR_EVENT_FIELDS if key in row}
                for row in entry
                if isinstance(row, dict)
            ]
    if data.get("status") == "view":
        day = data.get("selected_date")
        month = data.get("scope") == "mes"
        for field_name in ("events", "holidays"):
            rows = panel.get(field_name)
            if isinstance(rows, list):
                data[field_name] = [
                    {
                        key: row[key]
                        for key in _CALENDAR_EVENT_FIELDS | {"name"}
                        if key in row
                    }
                    for row in rows
                    if isinstance(row, dict) and (month or row.get("date") == day)
                ]
    return data


@dataclass(slots=True)
class _Observation:
    """Collect feature outputs while progress is sent on the existing worker protocol."""

    intent: str = ""
    terminal: dict[str, object] = field(default_factory=dict)
    evidence: dict[str, object] = field(default_factory=dict)
    speech: list[str] = field(default_factory=list)
    error: Exception | None = None

    def outcome(
        self, name: str, effect: ToolEffect, people: PeopleTurn | None, action: object
    ) -> ToolOutcome:
        """Classify domain status explicitly, preserving hard failures and partial results."""
        raw = self.terminal.get("data")
        data = dict(raw) if isinstance(raw, dict) else {}
        data.update(self.evidence)
        receipt = "".join(self.speech)
        status = data.get("status")
        event = self.terminal.get("event")
        if event == "ntfy":
            data = _notification_evidence(data)
        if event == "calendar":
            data = _calendar_evidence(data)
        if event == "weather":
            data = forecast_evidence(data)
        if isinstance(self.error, ResearchNoEvidence):
            return ToolOutcome("empty", data, error_code="empty_search")
        if self.terminal.get("phase") == "error" or self.error is not None:
            retryable = (
                effect == "read" and self.error is not None and _retryable(self.error)
            )
            result: ToolStatus = (
                "failed" if effect == "read" or event == "calendar" else "uncertain"
            )
            return ToolOutcome(result, data, receipt, "tool_failed", retryable)
        if event == "calendar":
            if status in ("not_owned", "unowned"):
                return ToolOutcome("failed", data, receipt, "not_authorized")
            if status == "not_found":
                return ToolOutcome("empty", data, receipt, "not_found")
            if effect == "read" and data.get("warning"):
                return ToolOutcome(
                    "partial", data, receipt, "holiday_source_unavailable"
                )
        if self.intent == "clarify":
            return ToolOutcome("clarify", data, receipt)
        if name == "consultar_web" and not (data.get("text") or data.get("sources")):
            return ToolOutcome("empty", data, receipt, "empty_search")
        if name == "consultar_clima" and not data:
            return ToolOutcome("empty", data, receipt, "empty_forecast")
        if name == NOTIFICATION_FUNCTION and people is not None and effect != "read":
            if not people.notification_completed(action):
                return ToolOutcome("partial", {}, receipt, "notification_unconfirmed")
        return ToolOutcome("success", data, receipt)


async def execute_tool(
    services: ToolServices,
    prepared: PreparedTool,
    *,
    conversation_id: str | None = None,
    people: PeopleTurn | None = None,
    extension: LocalTool | None = None,
    active: Callable[[], bool] = lambda: True,
    on_intent: Callable[[str], None] | None = None,
    step_index: int = 0,
    on_calendar_commit: CalendarCommit | None = None,
) -> AsyncGenerator[ToolOutcome | dict[str, object], None]:
    """Run one validated call with feature authorization and publish its observed outcome."""
    _check_active(active)
    call = prepared.call
    if call.name == START_REGISTRATION:
        yield {"event": "registration_started"}
        _check_active(active)
        yield ToolOutcome("success", receipt=NAME)
        return
    if extension is not None:
        try:
            data = await extension.execute(call.arguments)
        except Exception:
            _check_active(active)
            yield ToolOutcome("uncertain", error_code="tool_failed")
            return
        _check_active(active)
        yield ToolOutcome("success" if data else "empty", data)
        return
    observed = _Observation()
    if people is None and call.name == "calendario" and prepared.effect != "read":
        yield ToolOutcome(
            "failed",
            receipt=message("calendar.identity", spoken=True),
            error_code="not_authorized",
        )
        return

    def collect_result(evidence: dict[str, object]) -> None:
        """Capture provider evidence without invoking the reply writer."""
        observed.evidence = evidence

    def observe_intent(value: str) -> None:
        """Forward the feature's waiting-sound mode and capture clarification intent."""
        observed.intent = value
        if on_intent:
            on_intent(value)

    def observe_error(error: Exception) -> None:
        """Preserve error type for retry decisions while the transport handles diagnostics."""
        observed.error = error

    def commit(conn: sqlite3.Connection, result: CalendarResult) -> None:
        """Apply the request receipt in the domain's own SQLite transaction."""
        _check_active(active)
        if on_calendar_commit is not None and result.get("status") in {
            "created",
            "batch_created",
            "existing",
            "deleted",
            "deleted_many",
            "empty_scope",
        }:
            on_calendar_commit(conn, result)

    stream = execute_call(
        services,
        call,
        None,
        conversation_id=conversation_id,
        people=people,
        routed=True,
        search_query=prepared.search_query,
        on_intent=observe_intent,
        on_failure=observe_error,
        on_calendar_commit=commit if on_calendar_commit is not None else None,
        on_evidence=collect_result,
    )
    try:
        async with aclosing(stream):
            while True:
                _check_active(active)
                try:
                    with in_step(step_index):
                        part = await anext(stream)
                except StopAsyncIteration:
                    break
                _check_active(active)
                if isinstance(part, str):
                    observed.speech.append(part)
                    continue
                if part.get("phase") in ("done", "error"):
                    observed.terminal = part
                yield part
    except (AnswerError, PeopleError, OSError) as error:
        observed.error = error
    _check_active(active)
    yield observed.outcome(
        call.name, prepared.effect, people, call.arguments.get("acao")
    )
