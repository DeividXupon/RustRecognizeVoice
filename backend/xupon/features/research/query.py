"""Preserve public search terms and resolve the relative dates used by the query."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import regional

QUERY_LIMIT = 1200
TERM_LIMIT = 8
TERM_LENGTH = 120

_WEEKDAYS = (
    ("segunda-feira", "segunda", "monday"),
    ("terça-feira", "terça", "tuesday"),
    ("quarta-feira", "quarta", "wednesday"),
    ("quinta-feira", "quinta", "thursday"),
    ("sexta-feira", "sexta", "friday"),
    ("sábado", "sabado", "saturday"),
    ("domingo", "sunday"),
)
_WEEKDAY_INDEX = {
    name: index for index, names in enumerate(_WEEKDAYS) for name in names
}
_DAY_OFFSETS = {
    "anteontem": -2,
    "day before yesterday": -2,
    "ontem": -1,
    "yesterday": -1,
    "hoje": 0,
    "today": 0,
    "amanhã": 1,
    "amanha": 1,
    "tomorrow": 1,
    "depois de amanhã": 2,
    "depois de amanha": 2,
    "day after tomorrow": 2,
}
_PERIODS = {
    "week": (
        ("last week", "semana passada"),
        ("this week", "esta semana", "nesta semana", "essa semana"),
        ("next week", "próxima semana", "proxima semana", "semana que vem"),
    ),
    "month": (
        ("last month", "mês passado", "mes passado"),
        ("this month", "este mês", "neste mês", "este mes", "neste mes"),
        ("next month", "próximo mês", "proximo mes", "mês que vem", "mes que vem"),
    ),
    "year": (
        ("last year", "ano passado"),
        ("this year", "este ano", "neste ano"),
        ("next year", "próximo ano", "proximo ano", "ano que vem"),
    ),
}
_PERIOD_OFFSETS = {
    phrase: (unit, offset)
    for unit, groups in _PERIODS.items()
    for offset, group in enumerate(groups, start=-1)
    for phrase in group
}
_DATES = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        re.escape(phrase)
        for phrase in sorted((*_DAY_OFFSETS, *_PERIOD_OFFSETS), key=len, reverse=True)
    )
    + r"|(?:daqui a|in|há|ha) \d{1,3} (?:dias?|days?|semanas?|weeks?)"
    + r"|\d{1,3} (?:days?|weeks?) ago"
    + r"|(?:pr[oó]xim[oa]|[n]est[ea]|est[ea]|next|this|last|[úu]ltim[oa]) (?:"
    + "|".join(sorted(_WEEKDAY_INDEX, key=len, reverse=True))
    + r"))(?!\w)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SearchQuery:
    """Carry the outbound query and calendar evidence for the final writer."""

    text: str
    dates: dict[str, dict[str, str]] = field(default_factory=dict)


def local_search_date() -> date:
    """Use the installation's time zone for relative calendar references."""
    return datetime.now(ZoneInfo(regional().timezone)).date()


def _dated(day: date) -> dict[str, str]:
    """Include the weekday so the writer can apply schedules to the right day."""
    return {"date": day.isoformat(), "weekday": _WEEKDAYS[day.weekday()][-1].title()}


def _resolve(phrase: str, today: date) -> tuple[str, dict[str, str]]:
    """Map one recognized phrase to search terms and an exact day or period."""
    if (offset := _DAY_OFFSETS.get(phrase)) is not None:
        evidence = _dated(today + timedelta(days=offset))
        return evidence["date"], evidence
    period = _PERIOD_OFFSETS.get(phrase)
    if period:
        unit, offset = period
        if unit == "week":
            start = today + timedelta(days=offset * 7 - today.weekday())
            end = start + timedelta(days=6)
            return f"{start} {end}", {
                "start": start.isoformat(),
                "end": end.isoformat(),
            }
        if unit == "month":
            year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
            value = f"{year:04d}-{month + 1:02d}"
            return value, {"month": value}
        value = str(today.year + offset)
        return value, {"year": value}
    words = phrase.split()
    if words[-1] in _WEEKDAY_INDEX:
        weekday = _WEEKDAY_INDEX[words[-1]]
        delta = weekday - today.weekday()
        if words[0] in ("last", "último", "ultimo", "última", "ultima"):
            delta = -((-delta) % 7 or 7)
        elif words[0] in ("next", "próximo", "proximo", "próxima", "proxima"):
            delta = delta % 7 or 7
    else:
        count = next(int(word) for word in words if word.isdecimal())
        direction = -1 if words[0] in ("há", "ha") or words[-1] == "ago" else 1
        scale = 7 if any(word.startswith(("seman", "week")) for word in words) else 1
        delta = count * direction * scale
    evidence = _dated(today + timedelta(days=delta))
    return evidence["date"], evidence


def _literal(term: str) -> re.Pattern[str]:
    """Match a term without treating part of a longer word or version as equivalent."""
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w|\.\d)", re.IGNORECASE)


def _quoted_terms(utterance: str, terms: object) -> list[str]:
    """Verify that terms selected by the router are exact quotes of the request."""
    if not isinstance(terms, list):
        return []
    verified: list[str] = []
    for value in terms[:TERM_LIMIT]:
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= TERM_LENGTH:
            continue
        term = value.strip()
        if term not in verified and any(
            match.group() == term for match in _literal(term).finditer(utterance)
        ):
            verified.append(term)
    return verified


def prepare_search(
    arguments: Mapping[str, object], *, utterance: str = "", today: date | None = None
) -> SearchQuery:
    """Build a public search from selected arguments without forwarding the utterance."""
    query = arguments.get("consulta")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= QUERY_LIMIT:
        raise ValueError("Invalid public search query")
    literals = _quoted_terms(utterance, arguments.get("termos_exatos"))
    relative = _quoted_terms(utterance, arguments.get("datas_relativas"))
    missing: list[str] = []
    query = query.strip()
    for term in [
        *literals,
        *(phrase for phrase in relative if _DATES.fullmatch(phrase)),
    ]:
        query, count = _literal(term).subn(lambda _: term, query)
        if not count and term not in missing:
            missing.append(term)
    combined = " ".join((*missing, query))
    protected = [
        _literal(term).pattern for term in sorted(literals, key=len, reverse=True)
    ]
    protected.append(r"https?://\S+")
    pattern = re.compile(
        "(?P<literal>" + "|".join(protected) + ")|" + _DATES.pattern, re.IGNORECASE
    )
    dates: dict[str, dict[str, str]] = {}
    today = today if today is not None else local_search_date()

    def substitute(match: re.Match[str]) -> str:
        """Replace a recognized phrase and retain the same interpretation for the writer."""
        text = match.group()
        if match.group("literal") is not None:
            return text
        absolute, evidence = _resolve(text.casefold(), today)
        dates[text] = evidence
        return absolute

    return SearchQuery(pattern.sub(substitute, combined), dates)
