"""Canonical JSON tool descriptions, grouped by intent. Only enabled branches are exposed."""

from collections.abc import Sequence

from jsonschema import Draft202012Validator

from xupon.conversation.routing.contracts import RoutingError, ToolSpec
from xupon.conversation.tools import ToolCall
from xupon.features.research.query import QUERY_LIMIT, TERM_LENGTH, TERM_LIMIT

START_REGISTRATION = "start_registration"
ROUTE_DESCRIPTIONS = {
    "conversation.answer": "Conversation, greetings, explanations and how-to questions the assistant can answer directly.",
    "conversation.reset": "An explicit request to discard the conversation context or start a new conversation.",
    "research.web": "Use public external sources for research or time-sensitive facts. Purely conversational requests go to conversation.answer.",
    "tools.weather": "Weather conditions and forecasts for a place or configured home location.",
    "tools.calendar": "Inspect, add or remove personal calendar events. A request to create multiple events together is one batch operation.",
    "tools.people": "Start a speaker profile interview, or identify the author of a pending calendar operation.",
    "tools.notifications": "Show personal ntfy settings, resend the notification test or confirm receipt.",
    "needs_context": "The current request has a reference that the supplied records and pending question cannot resolve.",
    "clarify": "The user needs to clarify the intent before a branch can be selected.",
    "unavailable": "The user requests an action which has no enabled branch.",
}


def _object(properties: dict[str, object], *required: str) -> dict[str, object]:
    """Build a closed JSON object schema with the specified required properties."""
    schema: dict[str, object] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


def _string(description: str, **constraints: object) -> dict[str, object]:
    """Describe a text slot with the feature's length or enumeration constraints."""
    return {"type": "string", "description": description, **constraints}


def _search_quotes(description: str) -> dict[str, object]:
    """Describe bounded public phrases copied from the current request."""
    return {
        "type": "array",
        "description": description,
        "maxItems": TERM_LIMIT,
        "items": _string(
            "One verbatim public phrase.", minLength=1, maxLength=TERM_LENGTH
        ),
    }


_DATE = _string("Local date as YYYY-MM-DD.", pattern=r"^\d{4}-\d{2}-\d{2}$")
_EMPTY = _string("Omit this field or leave it empty.", maxLength=0)
_EVENT: dict[str, object] = {
    "data": _DATE,
    "titulo": _string(
        "Event title, preserving the user's wording.", minLength=1, maxLength=120
    ),
    "hora": _string(
        "Local HH:MM time, empty for all-day. For removal the existing 'dia inteiro' value selects an all-day event.",
        maxLength=11,
    ),
    "descricao": _string("Only details given by the user.", maxLength=1000),
}


def _calendar_action(
    action: str, fields: dict[str, object], *required: str
) -> dict[str, object]:
    """Bind a closed argument object to one calendar operation."""
    return _object(
        {"acao": _string("Operation to perform.", enum=[action]), **fields},
        "acao",
        *required,
    )


_CALENDAR_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": dict.fromkeys(
        ("acao", "data", "titulo", "hora", "descricao", "id", "escopo", "eventos"), {}
    ),
    "additionalProperties": False,
    "anyOf": [
        _calendar_action(
            "consultar",
            {
                "data": _DATE,
                "escopo": _string("Calendar view scope.", enum=["dia", "mes"]),
                **dict.fromkeys(("titulo", "hora", "descricao", "id"), _EMPTY),
            },
            "data",
        ),
        _calendar_action("criar", {**_EVENT, "id": _EMPTY}, "data", "titulo"),
        _calendar_action(
            "criar_lote",
            {
                "data": _string(
                    "Optional date of the first event.",
                    pattern=r"^(?:\d{4}-\d{2}-\d{2})?$",
                ),
                "eventos": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 50,
                    "items": _object(_EVENT, "data", "titulo"),
                },
                **dict.fromkeys(("titulo", "hora", "descricao", "id"), _EMPTY),
            },
            "eventos",
        ),
        _calendar_action(
            "remover",
            {
                "data": _DATE,
                "titulo": _string("Title of the event to remove.", maxLength=120),
                "hora": _EVENT["hora"],
                "id": _string("Exact stored event ID.", maxLength=128),
                "descricao": _EMPTY,
            },
            "data",
        ),
        _calendar_action(
            "remover_todos",
            {
                "data": _DATE,
                "escopo": _string("Bulk removal scope.", enum=["dia", "mes"]),
                **dict.fromkeys(("titulo", "hora", "descricao", "id"), _EMPTY),
            },
            "data",
            "escopo",
        ),
        _calendar_action(
            "remover_todos",
            {
                "data": _string(
                    "Optional date for the agenda scope.",
                    pattern=r"^(?:\d{4}-\d{2}-\d{2})?$",
                ),
                "escopo": _string("Entire agenda.", enum=["agenda"]),
                **dict.fromkeys(("titulo", "hora", "descricao", "id"), _EMPTY),
            },
            "escopo",
        ),
    ],
}
_TOOLS: dict[str, tuple[ToolSpec, ...]] = {
    "research.web": (
        ToolSpec(
            "consultar_web",
            "Search public sources only. Form a self-contained query from the user request "
            "and resolved public subjects. Exclude household details, credentials and private calendar data.",
            _object(
                {
                    "consulta": _string(
                        "Standalone public query with exact names, identifiers, numbers, places and time constraints.",
                        minLength=1,
                        maxLength=QUERY_LIMIT,
                    ),
                    "termos_exatos": _search_quotes(
                        "Relevant public names, identifiers, versions, numbers with units, places and absolute dates. "
                        "Copy each complete phrase verbatim from the utterance."
                    ),
                    "datas_relativas": _search_quotes(
                        "Relevant relative date expressions such as 'tomorrow' or 'ano que vem'. "
                        "Copy each expression verbatim from the utterance."
                    ),
                },
                "consulta",
            ),
        ),
    ),
    "tools.weather": (
        ToolSpec(
            "consultar_clima",
            "Get a local weather forecast for one day. Consult each requested date separately.",
            _object(
                {
                    "local": _string(
                        "City, optionally followed by state or country. Empty uses the configured city.",
                        maxLength=160,
                    ),
                    "pais": _string(
                        "Optional two-letter country code.",
                        pattern="^(?:[A-Za-z]{2})?$",
                    ),
                    "dias_a_frente": {
                        "type": "integer",
                        "description": "Days from today.",
                        "minimum": 0,
                        "maximum": 15,
                    },
                },
                "local",
                "dias_a_frente",
            ),
        ),
    ),
    "tools.calendar": (
        ToolSpec(
            "calendario",
            "Read local events and holidays. Create or remove events only on explicit request. "
            "For consultar, send data and optionally escopo (dia or mes). "
            "For criar, send data and titulo, plus any supplied hora and descricao. "
            "Use criar_lote with eventos for up to 50 events. An unspecified time means all day. "
            "For remover, give the date and the exact event ID or details that identify the event. "
            "Omit escopo for criar or remover. Reserve remover_todos for explicit bulk removal. "
            "Ask about missing dates or ambiguous targets.",
            _CALENDAR_SCHEMA,
        ),
    ),
    "tools.people": (
        ToolSpec(
            START_REGISTRATION,
            "Start the private profile and speaker registration interview on explicit request.",
            _object({}),
        ),
        ToolSpec(
            "informar_autor_calendario",
            "Identify the author of the pending calendar request.",
            _object(
                {
                    "nome": _string(
                        "Name explicitly supplied in the current utterance.",
                        minLength=1,
                        maxLength=80,
                    ),
                },
                "nome",
            ),
        ),
    ),
    "tools.notifications": (
        ToolSpec(
            "notificacoes_da_figura",
            "Handle the user's explicit notification setup request.",
            _object(
                {
                    "acao": _string(
                        "Requested notification action.",
                        enum=[
                            "mostrar_configuracao",
                            "confirmar_recebimento",
                            "reenviar_teste",
                        ],
                    ),
                    "nome": _string(
                        "Optional name explicitly provided in this turn.", maxLength=80
                    ),
                },
                "acao",
            ),
        ),
    ),
}


def tools_for(path: str) -> tuple[ToolSpec, ...]:
    """Return only the tool specifications owned by the requested route."""
    return _TOOLS.get(path, ())


def validate_call(call: ToolCall, tools: Sequence[ToolSpec]) -> ToolCall:
    """Check a model-proposed tool call before the feature can execute it.

    Args:
        call: The tool name and arguments returned by the intent model.
        tools: The enabled specifications for the selected branch of this turn.

    Returns:
        The original call after validation, with its arguments unchanged.

    Raises:
        RoutingError: The tool belongs to another branch, is disabled, or its
            arguments fail the branch's JSON Schema.
    """
    tool = next((spec for spec in tools if spec.name == call.name), None)
    if tool is None:
        raise RoutingError("The selected tool is unavailable in this branch")
    if not Draft202012Validator(tool.input_schema).is_valid(call.arguments):
        raise RoutingError("The tool arguments do not match its schema")
    return call
