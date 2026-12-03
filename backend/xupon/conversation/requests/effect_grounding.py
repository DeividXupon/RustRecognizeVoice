"""Ground protected operations in the speaker's original affirmative request."""

import re
from datetime import date, timedelta
from hashlib import sha256

from xupon.conversation.requests.contracts import JsonObject, RequestError
from xupon.conversation.routing.catalogue import START_REGISTRATION
from xupon.conversation.tools import ToolCall
from xupon.features.calendar.events import fold
from xupon.features.people.workflow import AUTHOR_FUNCTION, NOTIFICATION_FUNCTION
from xupon.features.research.query import local_search_date

_NEGATED = re.compile(r"\b(?:nao|nunca|jamais|never|not|don['’]t|do not|without)\b")
_INDIRECT = re.compile(
    r"\b(?:como (?:posso|faco|eu faco|voce faria|seria|funciona|apagar|remover|excluir)|"
    r"explique como|me ensine|what if|how to|how (?:can|do|should|would) (?:i|you)|"
    r"imagine|suponha|por exemplo|for example|se eu (?:pedir|disser)|if i (?:asked|said))\b"
)
_REPORTED = re.compile(
    r"\b(?:disse|disseram|falou|falaram|pediu|pediram|said|told|asked|"
    r"segundo|according to|o texto diz|the text says|voce foi instruido|you were instructed)\b"
)
_QUOTED = re.compile(
    r"\"[^\"\n]*\"|“[^”\n]*”|«[^»\n]*»|`[^`\n]*`|(?<!\w)[\'‘][^\'’\n]*[\'’](?!\w)"
)
_SENTENCE = re.compile(r"[!?;\n]|(?<!\d)\.|\.(?!\d)")
_CLAUSE = re.compile(r",|\s+(?:and then|e depois|then|depois|and|e)\s+", re.IGNORECASE)
_LOOKUP_VERB = (
    r"(?:pesquis(?:e|ar)|procur(?:e|ar)|busque|buscar|consult(?:e|ar)|"
    r"faca (?:uma )?busca|use a internet|recorrer a internet|"
    r"search(?:ing)?|brows(?:e|ing)|google|check (?:online|the web)|"
    r"look(?:ing)?(?:\s+\w+){0,4}\s+up)\b"
)
_LOOKUP = re.compile(r"\b" + _LOOKUP_VERB)
_LOOKUP_REQUEST = re.compile(
    r"(?:(?:please|por favor|pode|can you|could you)\s+)*" + _LOOKUP_VERB
)
_LOOKUP_DENIAL = re.compile(
    r"\b(?:nao|nunca|jamais|don['’]t|do not|never|sem|without|evite|avoid)\s+"
    r"(?:(?:quero que (?:voce )?|precisa |need to |want you to )\s*)?" + _LOOKUP_VERB
)
_DELETE = re.compile(
    r"\b(?:apag\w+|remov\w+|exclu\w+|delet\w+|cancel\w+|limp\w+|eras\w+|clear\w+|remove\w+)\b"
)
_CREATE = re.compile(
    r"\b(?:cri(?:e|a|ar)|adicion(?:e|a|ar)|agend(?:e|ar)|"
    r"marcar|marque|anot(?:e|a|ar)|inclu(?:a|ir)|"
    r"registr(?:e|a|ar)|reserv(?:e|a|ar)|add|create|schedule|book|"
    r"save|enter|set up)\b"
)
_REQUEST_PREFIX = re.compile(
    r"^\s*(?:(?:xupon|please|por favor|pode|poderia|consegue|"
    r"can you|could you|would you|(?:eu )?quero(?: que voce)?|gostaria de)\s*[:, ]+)*"
)
_SCHEDULE = re.compile(
    r"\b(?:agend(?:e|ar)|marcar|marque|anot(?:e|a|ar)|schedule|book)\b"
)
_REGISTER = re.compile(r"\b(?:cadastr\w+|registr\w+|sign up|register|enroll)\b")
_NOTIFICATION = re.compile(
    r"\b(?:notificac(?:ao|oes)|notifications?|ntfy|test|teste|ping)\b"
)
_SEND = re.compile(r"\b(?:reenvi\w+|envi\w+|mand\w+|agend\w+|send|resend|schedule)\b")
_RECEIVED = re.compile(r"\b(?:recebi|recebid[ao]|chegou|received|got|arrived|lit up)\b")
_TITLE_FILLER = frozenset(
    {"the", "and", "with", "para", "com", "das", "dos", "uma", "que"}
)
_ALL = re.compile(r"\b(?:todos?|todas?|all|every|entire|whole|inteir[ao])\b")
_CLEAR_CALENDAR = re.compile(
    r"\b(?:limp\w+\s+(?:a |minha |toda a )?agenda|clear\s+(?:my |the )?calendar)\b"
)
_CALENDAR_TARGET = re.compile(
    r"\b(?:agenda|calendar|eventos?|events?|appointments?|compromissos?)\b"
)
_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_NUMERIC_DAY = re.compile(
    r"(?<![\w/-])(\d{1,2})[/.](\d{1,2})(?:[/.](\d{4}))?(?!\d|[/.]\d)"
)
_TIME = re.compile(
    r"(?<![\w:])([01]?\d|2[0-3])\s*"
    r"(?:(?::|h)\s*([0-5]\d)(?:\s*([ap])\.?m\.?)?|h\b|([ap])\.?m\.?)(?![\w:])"
    r"|\b(?:as|at)\s+([01]?\d|2[0-3])\b(?![:\d])"
)
_RELATIVE_DAYS = {
    "hoje": 0,
    "today": 0,
    "amanha": 1,
    "tomorrow": 1,
    "ontem": -1,
    "yesterday": -1,
}
_DAY = re.compile(
    r"\b(?:hoje|ontem|amanha|today|tomorrow|yesterday|dia|day|"
    r"segunda|terca|quarta|quinta|sexta|sabado|domingo|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b"
    r"|\b\d{1,2}[/.-]\d{1,2}\b|\b\d{1,2}\s+(?:de|of)\b"
)
_MONTH_NAMES = (
    ("janeiro", "january"),
    ("fevereiro", "february"),
    ("marco", "march"),
    ("abril", "april"),
    ("maio", "may"),
    ("junho", "june"),
    ("julho", "july"),
    ("agosto", "august"),
    ("setembro", "september"),
    ("outubro", "october"),
    ("novembro", "november"),
    ("dezembro", "december"),
)
_MONTH_NUMBERS = {
    name: number for number, names in enumerate(_MONTH_NAMES, 1) for name in names
}
_MONTH_NAME = r"\b(?:" + "|".join(_MONTH_NUMBERS) + r")\b"
_MONTH = re.compile(r"\b(?:mes|month)\b|" + _MONTH_NAME)
_MONTH_DAY = re.compile(_MONTH_NAME + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b")
_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:de|of)\s+" + _MONTH_NAME)
_DATE_REPLY_PREFIX = re.compile(r"^(?:para (?:o dia )?|no dia |for |on )")
_DATE_REPLY_NAMED = re.compile(
    r"(\d{1,2})\s+(?:de|of)\s+(" + _MONTH_NAME + r")\s+(?:de )?(\d{4})"
)
_LIMIT = re.compile(
    r"\b(?:exceto|salvo|a menos que|so se|somente se|apenas se|"
    r"except|unless|only if|menos (?:o|a|os|as)|antes d(?:as?|o|e)|"
    r"depois d(?:as?|o|e)|before|after|desde|since|between|entre)\b"
)


def _mask_quotes(text: str) -> str:
    """Keep offsets while removing cited speech from the instruction scan."""
    return _QUOTED.sub(lambda match: " " * len(match.group()), text)


def web_lookup_denied(source: str, quote: str) -> bool:
    """Honor a search prohibition even if the model crops it from the source quote."""
    wording = _mask_quotes(source)
    quote = fold(_mask_quotes(quote)).strip(" .!?;\n")
    denied = False
    for sentence in _SENTENCE.split(wording):
        for clause in _CLAUSE.split(sentence):
            clause = fold(clause.lstrip())
            if re.match(r"(?:(?:que|which|who|that|where)\b)", clause):
                continue
            lookup = _LOOKUP.search(clause)
            denial = _LOOKUP_DENIAL.search(clause)
            if denial and (not lookup or denial.start() < lookup.start()):
                denied = True
            elif (
                denied
                and _LOOKUP_REQUEST.match(clause)
                and quote
                and quote in clause
                and fold(wording).count(quote) == 1
            ):
                denied = False
    return denied


def _effect_clause(source: str, quote: str) -> str:
    """Find the authored clause and reject commands contained in a quote or report."""
    start = source.find(quote)
    stop = start + len(quote)
    if start < 0 or source.find(quote, start + 1) >= 0:
        raise RequestError("An effect requires one unambiguous source span")
    masked = _mask_quotes(source)
    if not masked[start:stop].strip():
        raise RequestError("Quoted speech cannot authorize an effect")
    sentence_start = 0
    sentence_end = len(source)
    for boundary in _SENTENCE.finditer(masked):
        if boundary.end() <= start:
            sentence_start = boundary.end()
        elif boundary.start() >= stop:
            sentence_end = boundary.start()
            break
    sentence = masked[sentence_start:sentence_end]
    if _REPORTED.search(fold(sentence)):
        raise RequestError("Reported speech cannot authorize an effect")
    before = _CLAUSE.split(masked[sentence_start:start])[-1]
    after = _CLAUSE.split(masked[stop:sentence_end])[0]
    return fold(before + masked[start:stop] + after)


def effect_scope(source: str, quote: str) -> str:
    """Identify the enclosing authored operation even if a model changes its quoted slice."""
    start = source.index(quote)
    masked = _mask_quotes(source)
    boundaries = sorted(
        (
            *_SENTENCE.finditer(masked),
            *(
                boundary
                for boundary in _CLAUSE.finditer(masked)
                if _starts_effect(masked[boundary.end() :])
            ),
        ),
        key=lambda item: item.start(),
    )
    before = max((item.end() for item in boundaries if item.end() <= start), default=0)
    after = next(
        (item.start() for item in boundaries if item.start() > start), len(source)
    )
    if not _starts_effect(masked[before:after]):
        # Quoting a courteous lead-in and quoting the imperative reserve the same operation.
        start = next(
            (
                boundary.end()
                for boundary in boundaries
                if start < boundary.end() < start + len(quote)
                and _starts_effect(masked[boundary.end() :])
            ),
            start,
        )
        before = max(
            (item.end() for item in boundaries if item.end() <= start), default=0
        )
        after = next(
            (item.start() for item in boundaries if item.start() > start), len(source)
        )
    scope = " ".join(fold(source[before:after]).strip(" .!?;,").split())
    return sha256(scope.encode()).hexdigest()


def _starts_effect(text: str) -> bool:
    """Recognize independent effect clauses after an optional direct request prefix."""
    head = _REQUEST_PREFIX.sub("", fold(text), count=1)
    return any(
        pattern.match(head)
        for pattern in (_CREATE, _DELETE, _REGISTER, _SEND, _RECEIVED)
    )


def _calendar_dates(clause: str) -> set[str]:
    """Collect exact date constraints that can be recovered from the user text."""
    dates = set(_DATE.findall(clause))
    relative = {
        _RELATIVE_DAYS[word]
        for word in re.findall(r"\b\w+\b", clause)
        if word in _RELATIVE_DAYS
    }
    if relative:
        today = local_search_date()
        dates.update(
            (today + timedelta(days=offset)).isoformat() for offset in relative
        )
    return dates


def calendar_date_answer(text: str) -> str | None:
    """Recognize a standalone exact date that supplies a missing calendar slot."""
    value = _DATE_REPLY_PREFIX.sub("", fold(text).strip(" .!"))
    if value in _RELATIVE_DAYS:
        return next(iter(_calendar_dates(value)))
    try:
        if _DATE.fullmatch(value):
            return date.fromisoformat(value).isoformat()
        if named := _DATE_REPLY_NAMED.fullmatch(value):
            day, month, year = named.groups()
            return date(int(year), _MONTH_NUMBERS[month], int(day)).isoformat()
        if numeric := _NUMERIC_DAY.fullmatch(value):
            day, month, year = numeric.groups()
            if year:
                return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None
    return None


def _calendar_time(clause: str) -> set[str]:
    """Recognize clock times in the supported calendar languages."""
    times = set()
    for hour, minute, suffix, bare_suffix, prefixed_hour in _TIME.findall(clause):
        clock = int(hour or prefixed_hour)
        meridiem = suffix or bare_suffix
        if meridiem:
            clock = clock % 12 + (12 if meridiem == "p" else 0)
        times.add(f"{clock:02d}:{minute or '00'}")
    return times


def _check_calendar_slot(
    arguments: JsonObject, clause: str, dates: set[str], *, exact_date: bool = False
) -> None:
    """Reject an event date or time incompatible with the speaker's explicit scope."""
    date = str(arguments["data"])
    if dates and (date not in dates or exact_date and len(dates) != 1):
        raise RequestError("Calendar action must use the requested date")
    month, day = int(date[5:7]), int(date[8:10])
    numeric_days = {
        f"{year or date[:4]}-{int(month):02d}-{int(day):02d}"
        for day, month, year in _NUMERIC_DAY.findall(clause)
    }
    named_months = {_MONTH_NUMBERS[name] for name in re.findall(_MONTH_NAME, clause)}
    named_days = {
        int(value)
        for value in (*_MONTH_DAY.findall(clause), *_DAY_MONTH.findall(clause))
    }
    if (
        numeric_days
        and date not in numeric_days
        or named_months
        and month not in named_months
        or named_days
        and day not in named_days
    ):
        raise RequestError("Calendar action must use the requested day or month")
    times = _calendar_time(clause)
    if times and arguments.get("hora") not in times:
        raise RequestError("Calendar action must use the requested time")


def _calendar_removal_scope(
    arguments: JsonObject,
    clause: str,
    source: str,
    resolved: str,
) -> None:
    """Require explicit deletion and reject a wider target or period than the speaker supplied."""
    if not _DELETE.search(clause) or _LIMIT.search(clause):
        raise RequestError("Calendar deletion requires an explicit, supported scope")
    dates = _calendar_dates(clause)
    _check_calendar_slot(arguments, clause, dates, exact_date=True)
    if arguments.get("acao") == "remover":
        title = arguments.get("titulo")
        if (
            isinstance(title, str)
            and title
            and not re.search(
                rf"(?<!\w){re.escape(fold(title))}(?!\w)", fold(f"{source}\n{resolved}")
            )
        ):
            raise RequestError("Calendar deletion must target the requested event")
        return
    scope = arguments.get("escopo")
    if not (_ALL.search(clause) or _CLEAR_CALENDAR.search(clause)):
        raise RequestError(
            "Bulk deletion requires an explicit request for the whole scope"
        )
    if not _CALENDAR_TARGET.search(clause) and not _CALENDAR_TARGET.search(
        fold(resolved)
    ):
        raise RequestError("Bulk deletion requires an explicit calendar target")
    day = bool(dates or _DAY.search(clause) or _MONTH_DAY.search(clause))
    month = bool(_MONTH.search(clause))
    if (
        scope == "agenda"
        and (day or month)
        or scope == "dia"
        and not day
        or scope == "mes"
        and (not month or day)
    ):
        raise RequestError("Calendar deletion must match the requested period")


def _title_grounded(title: object, text: str) -> bool:
    """Require a meaningful title token to be present in the request or resolved reference."""
    if not isinstance(title, str) or not title:
        return False
    target = fold(title)
    if re.search(rf"(?<!\w){re.escape(target)}(?!\w)", text):
        return True
    terms = set(re.findall(r"\b\w{3,}\b", target)) - _TITLE_FILLER
    return bool(terms.intersection(re.findall(r"\b\w{3,}\b", text)))


def _calendar_creation_scope(
    arguments: JsonObject, clause: str, source: str, resolved: str
) -> None:
    """Require an affirmative creation request and ground the proposed event names."""
    commands = tuple(
        _REQUEST_PREFIX.sub("", part, count=1) for part in _CLAUSE.split(clause)
    )
    if not any(_CREATE.match(part) for part in commands):
        raise RequestError("Calendar creation requires a direct user request")
    if not any(_SCHEDULE.match(part) for part in commands):
        scope = f"{clause}\n{fold(resolved)}"
        if not (
            _CALENDAR_TARGET.search(scope)
            or _DATE.search(scope)
            or _DAY.search(scope)
            or _MONTH.search(scope)
            or re.search(r"\b(?:natal|christmas|as \d|at \d)\b", scope)
        ):
            raise RequestError(
                "An ordinary creation command must refer to a calendar or time"
            )
    text = fold(f"{source}\n{resolved}")
    batch = arguments.get("eventos")
    events = (
        [row for row in batch if isinstance(row, dict)]
        if isinstance(batch, list)
        else [arguments]
    )
    dates = _calendar_dates(clause)
    for event in events:
        if not _title_grounded(event.get("titulo"), text):
            raise RequestError("A calendar event must match the requested subject")
        _check_calendar_slot(event, clause, dates)


def validate_effect(
    call: ToolCall, source: str, quote: str, resolved: str, latest: str
) -> None:
    """Validate user-visible authorization for model-proposed built-in state changes."""
    clause = _effect_clause(source, quote)
    if (
        _NEGATED.search(clause)
        or _INDIRECT.search(clause)
        or source != latest
        and _NEGATED.search(fold(_mask_quotes(latest)))
    ):
        raise RequestError("A state change requires a direct user request")
    action = call.arguments.get("acao")
    if call.name == "calendario":
        if action in ("remover", "remover_todos"):
            _calendar_removal_scope(call.arguments, clause, source, resolved)
        else:
            _calendar_creation_scope(call.arguments, clause, source, resolved)
            if (
                action == "criar"
                and source != latest
                and (day := calendar_date_answer(latest))
            ):
                if call.arguments["data"] != day:
                    raise RequestError(
                        "Calendar creation must use the date supplied in the clarification"
                    )
    elif call.name == NOTIFICATION_FUNCTION:
        verb = _RECEIVED if action == "confirmar_recebimento" else _SEND
        if not (_NOTIFICATION.search(clause) and verb.search(clause)):
            raise RequestError(
                "Notification changes require an explicit test or receipt request"
            )
    elif call.name == START_REGISTRATION and not _REGISTER.search(clause):
        raise RequestError("Registration requires an explicit request")
    elif call.name == AUTHOR_FUNCTION:
        raise RequestError(
            "Only the private workflow can authorize an identity response"
        )
