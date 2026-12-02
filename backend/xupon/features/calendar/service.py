"""Validate calendar operations, commit events in SQLite and include regional holidays in reports."""

from __future__ import annotations

import asyncio
import json
import queue
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from xupon.bootstrap.protocol import CalendarView
from xupon.bootstrap.regional import message as localized
from xupon.bootstrap.regional import regional
from xupon.features.calendar.events import CalendarError, parse_date, validate_arguments
from xupon.features.calendar.holidays import (
    Holiday,
    HolidaySource,
    HolidaySourceUnavailable,
)
from xupon.features.calendar.records import CalendarCommit, CalendarResult
from xupon.features.calendar.sqlite_store import CalendarStore
from xupon.voice_interaction.events import EventPublisher

FUNCTION = "calendario"


def declaration() -> dict[str, object]:
    """Localize calendar tool fields for the active installation."""
    return {
        "name": FUNCTION,
        "description": localized("service.read_create_or_remove_local_personal"),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "acao": {
                    "type": "STRING",
                    "enum": [
                        "consultar",
                        "criar",
                        "criar_lote",
                        "remover",
                        "remover_todos",
                    ],
                },
                "data": {
                    "type": "STRING",
                    "description": localized(
                        "service.exact_yyyy_mm_dd_date_in", TIMEZONE=regional().timezone
                    ),
                },
                "titulo": {
                    "type": "STRING",
                    "description": localized(
                        "service.for_creation_use_a_concise_faithful"
                    ),
                },
                "hora": {
                    "type": "STRING",
                    "description": localized("service.for_creation_give_hh_mm_or"),
                },
                "id": {
                    "type": "STRING",
                    "description": localized(
                        "service.optional_for_removal_only_the_exact"
                    ),
                },
                "descricao": {
                    "type": "STRING",
                    "description": localized(
                        "service.relevant_details_supplied_by_the_user"
                    ),
                },
                "escopo": {
                    "type": "STRING",
                    "enum": ["agenda", "dia", "mes"],
                    "description": localized("service.for_a_view_dia_means_day"),
                },
                "eventos": {
                    "type": "ARRAY",
                    "minItems": 1,
                    "maxItems": 50,
                    "description": localized(
                        "service.required_only_for_criar_lote_include"
                    ),
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "data": {
                                "type": "STRING",
                                "description": localized(
                                    "service.exact_yyyy_mm_dd_date"
                                ),
                            },
                            "titulo": {"type": "STRING"},
                            "hora": {
                                "type": "STRING",
                                "description": localized(
                                    "service.hh_mm_or_an_empty_string"
                                ),
                            },
                            "descricao": {"type": "STRING"},
                        },
                        "required": ["data", "titulo"],
                    },
                },
            },
            "required": ["acao"],
        },
    }


def instruction() -> str:
    """Add current local calendar context and permitted operations to the selection prompt."""
    now = datetime.now(ZoneInfo(regional().timezone))
    return localized(
        "service.use_calendario_for_personal_calendar_views",
        TIMEZONE=regional().timezone,
        value2=now.isoformat(timespec="minutes"),
    )


def confirmation(result: CalendarResult) -> str | None:
    """Speak a mutation only when its affected event ID and title match the committed result."""
    status = result.get("status") or ("created" if result.get("created") else "")
    if status not in ("created", "existing", "deleted") or not result.get("event_id"):
        return None
    affected = result.get("affected_event")
    if not isinstance(affected, dict):
        affected = next(
            (e for e in result.get("events", []) if e.get("id") == result["event_id"]),
            None,
        )
    if (
        not affected
        or affected.get("id") != result["event_id"]
        or not isinstance(affected.get("title"), str)
        or not affected["title"].strip()
    ):
        return None
    try:
        day = parse_date(affected.get("date")).strftime("%d/%m/%Y")
    except CalendarError:
        return None
    if regional().speech_catalog == "en":
        from xupon.features.calendar.english import event_confirmation

        return event_confirmation(status, affected)
    title = affected["title"].strip()
    hour = affected.get("time", "")
    when = f" em {day}" + (f" às {hour}" if hour else ", como evento de dia inteiro")
    if status == "deleted":
        return f"Removi “{title}” do calendário{when}."
    if status == "existing":
        return f"“{title}” já está no calendário{when}."
    return f"Anotei “{title}” no calendário{when}."


def spoken_result(result: CalendarResult) -> str:
    """Format the committed outcome, ambiguity or selected period using the current speech locale."""
    status = result.get("status")
    if regional().speech_catalog == "en" and status not in (
        "created",
        "existing",
        "deleted",
    ):
        from xupon.features.calendar.english import spoken_result as english_result

        try:
            return english_result(result)
        except (KeyError, ValueError, TypeError) as error:
            raise CalendarError("The calendar returned an invalid result.") from error
    if status == "batch_created":
        new, existing = result["created_count"], result["existing_count"]
        text = (
            (
                f"Anotei {new} "
                + ("novo evento" if new == 1 else "novos eventos")
                + " no calendário."
            )
            if new
            else "Nenhum evento novo foi criado."
        )
        if existing:
            text += f" {existing} " + (
                "evento já estava cadastrado."
                if existing == 1
                else "eventos já estavam cadastrados."
            )
        return text
    if status in ("deleted_many", "empty_scope"):
        day = parse_date(result["selected_date"]).strftime("%d/%m/%Y")
        scope = {
            "agenda": "da agenda inteira",
            "dia": f"de {day}",
            "mes": f"de {day[3:]}",
        }[result["scope"]]
        count = result["removed_count"]
        owner = result.get("removal_author", "")
        kept = (
            " Os eventos de outras pessoas ou sem autoria foram mantidos."
            if result.get("protected_count")
            else ""
        )
        if not count:
            return f"Não havia eventos de {owner} para remover {scope}." + kept
        return (
            f"Removi {count} "
            + ("evento pessoal " if count == 1 else "eventos pessoais ")
            + scope
            + f", de {owner}. Os feriados foram mantidos."
            + kept
        )
    if status in ("created", "existing", "deleted"):
        confirmed = confirmation(result)
        if not confirmed:
            raise CalendarError(
                localized("service.the_outcome_of_this_calendar_operation")
            )
        return confirmed
    day = parse_date(result.get("selected_date")).strftime("%d/%m/%Y")
    if status == "not_found":
        return f"Não encontrei esse evento em {day}. Nada foi removido."
    if status == "not_owned":
        return "Esse evento pertence a outra pessoa. Nada foi removido."
    if status == "unowned":
        return "Esse evento ainda não tem autoria cadastrada. É preciso definir de quem ele é antes de remover. Nada foi apagado."
    if status == "ambiguous":
        candidates = result.get("candidates", [])
        choices = "; ".join(
            f"“{e['title']}”"
            + (f" às {e['time']}" if e.get("time") else ", dia inteiro")
            for e in candidates[:3]
        )
        return f"Nada foi removido. Qual evento de {day}: {choices}" + (
            "; ou outro?" if len(candidates) > 3 else "?"
        )
    if status != "view":
        raise CalendarError(
            localized("service.the_calendar_returned_an_unknown_result")
        )
    # The query covers a single month. Name that month so an empty result is scoped correctly.
    period = day if result.get("scope") == "dia" else day[3:]
    events = result.get("events", [])
    if result.get("scope") == "dia":
        events = [e for e in events if e["date"] == result["selected_date"]]
    if events:
        items = "; ".join(
            f"“{e['title']}” em {parse_date(e['date']).strftime('%d/%m')}"
            + (f" às {e['time']}" if e.get("time") else ", dia inteiro")
            for e in events[:3]
        )
        text = f"Eventos em {period}: {items}."
        if len(events) > 3:
            text += f" Há mais {len(events) - 3} no calendário."
    else:
        text = f"Não há eventos pessoais em {period}."
    holidays = [
        h["name"]
        for h in result.get("holidays", [])
        if h["date"] == result["selected_date"]
    ]
    if holidays:
        text += f" Em {day}: {', '.join(holidays)}."
    if result.get("warning"):
        text += " A consulta de feriados está indisponível ou desatualizada."
    return text


class CalendarService:
    """Own calendar operations, regional holidays and the inventory available to intent selection."""

    def routing_context(self) -> str:
        """Describe a bounded snapshot of the local inventory for resolving calendar references."""
        return localized(
            "service.current_local_calendar_inventory_treat_it"
        ) + json.dumps(self.store.routing_snapshot(), ensure_ascii=False)

    def __init__(
        self,
        store: CalendarStore | None = None,
        holiday_source: HolidaySource | None = None,
    ) -> None:
        """Bind the SQLite store and optional regional holiday provider."""
        self.store = store if store is not None else CalendarStore()
        self.holiday_source = holiday_source

    async def holidays(self, year: int) -> tuple[list[Holiday], str]:
        """Fetch or reuse the year's region-specific holiday cache and return a user-facing warning on fallback."""
        region = regional().holiday_region
        source = self.holiday_source
        if not region:
            return [], ""
        if source is None or source.region != region:
            return [], localized("holidays.unsupported", region=region)
        cached = self.store.cached_holidays(year, source)
        if cached and time.time() - cached[0] < 7 * 86400:
            return cached[1], ""
        try:
            holidays = await source.fetch(year)
            self.store.save_holidays(year, source, holidays)
            return holidays, ""
        except (HolidaySourceUnavailable, CalendarError):
            if cached:
                return cached[1], localized("calendar.holidays_cache", spoken=True)
            return [], localized("calendar.holidays_offline", spoken=True)

    async def execute(
        self,
        arguments: dict[str, object],
        author: dict[str, str] | None = None,
        *,
        on_commit: CalendarCommit | None = None,
    ) -> CalendarResult:
        """Validate action and author, fetch holidays, then commit the operation and return its resulting view."""
        args = validate_arguments(arguments)
        if args["acao"] in ("remover", "remover_todos") and author is None:
            raise CalendarError(localized("calendar.identity", spoken=True))
        if author is not None and (
            not isinstance(author, dict)
            or set(author) != {"id", "name"}
            or not isinstance(author["id"], str)
            or not re.fullmatch(r"[a-z][a-z0-9]{0,39}", author["id"])
            or not isinstance(author["name"], str)
            or not 1 <= len(author["name"]) <= 80
        ):
            raise CalendarError(localized("calendar.author_invalid", spoken=True))
        selected = parse_date(args["data"])
        holidays, warning = await self.holidays(selected.year)
        # Commit after the final await so turn cancellation cannot leave a detached writer updating
        # the records.
        result = self.store.apply_and_read(args, author, on_commit=on_commit)
        return {
            "selected_date": args["data"],
            "today": datetime.now(ZoneInfo(regional().timezone)).date().isoformat(),
            "timezone": regional().timezone,
            **result,
            "holidays": [
                h for h in holidays if h["date"].startswith(args["data"][:7] + "-")
            ],
            "holiday_source": (
                self.holiday_source.name
                if self.holiday_source
                and self.holiday_source.region == regional().holiday_region
                else ""
            ),
            "warning": warning,
            "notifications_enabled": author is not None,
        }


class CalendarBrowser:
    """Run keyboard browsing off the capture thread and emit only the latest requested view."""

    def __init__(self, emit: EventPublisher, service: CalendarService) -> None:
        """Initialize a single-slot request queue and start its worker lazily."""
        self.emit = emit
        self.service = service
        self.jobs: queue.Queue[tuple[int, str] | None] = queue.Queue(maxsize=1)
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.latest = 0
        self.closed = threading.Event()

    def submit(self, command: CalendarView) -> None:
        """Replace an obsolete view request with the latest selected date."""
        request = command.get("request")
        selected = (
            command.get("date")
            or datetime.now(ZoneInfo(regional().timezone)).date().isoformat()
        )
        if type(request) is not int or request <= 0:
            return
        with self.lock:
            if self.closed.is_set():
                return
            self.latest = request
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                pass
            self.jobs.put_nowait((request, selected))
            if self.thread is None:
                self.thread = threading.Thread(
                    target=self._run, name="calendar-browser", daemon=True
                )
                self.thread.start()

    def _run(self) -> None:
        """Read the requested date and publish the result only if its request is still current."""
        while True:
            job = self.jobs.get()
            if job is None or self.closed.is_set():
                return
            request, selected = job
            try:
                data = asyncio.run(
                    self.service.execute({"acao": "consultar", "data": selected})
                )
                fields: dict[str, object] = dict(phase="done", data=data, message="")
            except CalendarError as error:
                fields = dict(phase="error", data=None, message=str(error))
            except Exception:
                fields = dict(
                    phase="error",
                    data=None,
                    message=localized("service.unable_to_open_the_calendar"),
                )
            with self.lock:
                if request == self.latest and not self.closed.is_set():
                    self.emit("calendar_view", request=request, **fields)

    def close(self) -> None:
        """Cancel pending views and wake the browser thread."""
        with self.lock:
            self.closed.set()
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                pass
            self.jobs.put_nowait(None)
        if self.thread:
            self.thread.join(timeout=0.05)
