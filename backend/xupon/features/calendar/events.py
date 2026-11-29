"""Validate the dates and tool arguments used by local calendar operations."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Literal, NotRequired, TypeAlias, TypedDict
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message, regional


class EventInput(TypedDict):
    """A normalized event. Empty time denotes an all-day entry."""

    data: str
    titulo: str
    hora: str
    descricao: str


class SingleEvent(EventInput):
    """Select, create or remove an individual event with optional lookup scope."""

    acao: Literal["consultar", "criar", "remover"]
    id: str
    escopo: NotRequired[str]


class CreateBatch(TypedDict):
    """Create the listed events atomically and focus the returned view on the first date."""

    acao: Literal["criar_lote"]
    data: str
    eventos: list[EventInput]


class RemoveScope(TypedDict):
    """Limit bulk removal to the identified author's agenda, day or month."""

    acao: Literal["remover_todos"]
    data: str
    escopo: str


CalendarCommand: TypeAlias = SingleEvent | CreateBatch | RemoveScope


class CalendarError(RuntimeError):
    """A calendar failure safe to present to the requesting user."""

    pass


def parse_date(value: object) -> date:
    """Require an ISO calendar date in the supported range."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise CalendarError(message("calendar.date_required", spoken=True))
    try:
        result = date.fromisoformat(value)
    except ValueError as error:
        raise CalendarError(message("calendar.date_invalid", spoken=True)) from error
    if not 1900 <= result.year <= 2199:
        raise CalendarError(message("calendar.year_range", spoken=True))
    return result


def validate_arguments(args: object) -> CalendarCommand:
    """Normalize one allowed operation, validate its date, time and text bounds, and reject ambiguous extra fields."""
    if (
        not isinstance(args, dict)
        or "acao" not in args
        or set(args)
        - {"acao", "data", "titulo", "hora", "descricao", "id", "escopo", "eventos"}
        or args["acao"]
        not in ("consultar", "criar", "criar_lote", "remover", "remover_todos")
    ):
        raise CalendarError(message("calendar.incomplete", spoken=True))
    action = args["acao"]
    if action == "criar_lote":
        items = args.get("eventos")
        if (
            not isinstance(items, list)
            or not 1 <= len(items) <= 50
            or any(args.get(k) for k in ("titulo", "hora", "descricao", "id", "escopo"))
        ):
            raise CalendarError(message("calendar.batch_range", spoken=True))
        clean: list[EventInput] = []
        for item in items:
            if not isinstance(item, dict) or set(item) - {
                "data",
                "titulo",
                "hora",
                "descricao",
            }:
                raise CalendarError(message("calendar.batch_invalid", spoken=True))
            normalized = validate_arguments(dict(item, acao="criar"))
            assert normalized["acao"] == "criar"
            clean.append(
                {
                    "data": normalized["data"],
                    "titulo": normalized["titulo"],
                    "hora": normalized["hora"],
                    "descricao": normalized["descricao"],
                }
            )
        return {"acao": "criar_lote", "data": clean[0]["data"], "eventos": clean}
    if "eventos" in args or (
        action not in ("remover_todos", "consultar") and "escopo" in args
    ):
        raise CalendarError(message("calendar.batch_wrong", spoken=True))
    if action == "remover_todos":
        if args.get("escopo") not in ("agenda", "dia", "mes") or any(
            args.get(k) for k in ("titulo", "hora", "descricao", "id")
        ):
            raise CalendarError(message("calendar.remove_scope", spoken=True))
        selected = args.get("data")
        if not selected and args["escopo"] == "agenda":
            selected = datetime.now(ZoneInfo(regional().timezone)).date().isoformat()
        return {
            "acao": "remover_todos",
            "data": parse_date(selected).isoformat(),
            "escopo": args["escopo"],
        }
    selected = parse_date(args.get("data"))
    fields: dict[str, str] = {}
    if action == "consultar" and args.get("escopo", "dia") not in ("dia", "mes"):
        raise CalendarError(message("calendar.view_scope", spoken=True))
    for key, limit in (("titulo", 120), ("hora", 11), ("descricao", 1000), ("id", 128)):
        value = args.get(key, "")
        if (
            not isinstance(value, str)
            or len(value) > limit
            or any(not c.isprintable() and c != "\n" for c in value)
        ):
            raise CalendarError(message("calendar.event_invalid", spoken=True))
        fields[key] = " ".join(value.split())
    single: SingleEvent = {
        "acao": action,
        "data": selected.isoformat(),
        "titulo": fields["titulo"],
        "hora": fields["hora"],
        "descricao": fields["descricao"],
        "id": fields["id"],
    }
    if action == "consultar":
        single["escopo"] = args.get("escopo", "dia")
    all_day = single["acao"] == "remover" and single["hora"] == "dia inteiro"
    if (
        single["hora"]
        and not all_day
        and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", single["hora"])
    ):
        raise CalendarError(message("calendar.time_invalid", spoken=True))
    if single["acao"] == "criar" and not single["titulo"]:
        raise CalendarError(message("calendar.title_missing", spoken=True))
    if single["acao"] == "consultar" and any(
        fields[k] for k in ("titulo", "hora", "descricao", "id")
    ):
        raise CalendarError(message("calendar.view_wrong", spoken=True))
    if single["acao"] != "remover" and single["id"]:
        raise CalendarError(message("service.ids_can_only_identify_events_for"))
    if single["acao"] == "remover" and single["descricao"]:
        raise CalendarError(message("service.identify_the_event_by_title_date"))
    return single


def fold(text: str) -> str:
    """Strip accents and case distinctions for calendar title matching without mutating stored text."""
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(c)
    )
