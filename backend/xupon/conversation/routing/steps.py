"""Prepare a validated prefix of the user's ordered requests before executing it."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

from xupon.conversation.routing.catalogue import (
    START_REGISTRATION,
    tools_for,
    validate_call,
)
from xupon.conversation.routing.contracts import (
    Clarification,
    IntentRouter,
    RouteContext,
    RouteStep,
    RoutingError,
    ToolSpec,
)
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.calendar.events import validate_arguments as validate_calendar
from xupon.features.calendar.service import instruction as calendar_instruction
from xupon.features.research.query import (
    SearchQuery,
    local_search_date,
    prepare_search,
    quoted_terms,
)
from xupon.features.weather.forecast import (
    instruction as weather_instruction,
    validate_arguments as validate_forecast,
)
from xupon.storage.routing_trace import trace


@dataclass(frozen=True, slots=True)
class LocalTool:
    """A local extension's declaration and executable handler."""

    spec: ToolSpec
    execute: Callable[[dict[str, object]], Awaitable[dict[str, object]]]


@dataclass(slots=True)
class Prepared:
    """A validated route selection ready for dispatch or clarification."""

    step: RouteStep
    index: int
    call: ToolCall | None = None
    missing: Clarification | None = None
    successful: bool = False
    search: SearchQuery | None = None
    prior_search_terms: tuple[str, ...] = ()


class RegistrationAlone(RoutingError):
    """An interview takes over the microphone until it finishes."""


def available(
    services: ToolServices, people: bool, extensions: Mapping[str, LocalTool]
) -> tuple[str, ...]:
    """Enumerate paths enabled by the installed feature services and extensions."""
    candidates = {
        "research.web": services.research is not None,
        "tools.weather": services.weather is not None,
        "tools.calendar": services.calendar is not None,
        "tools.people": people,
        "tools.notifications": people,
    }
    return (*[name for name, enabled in candidates.items() if enabled], *extensions)


def specifications(
    step: RouteStep, extensions: Mapping[str, LocalTool]
) -> tuple[ToolSpec, ...]:
    """Limit the model's function declarations to the selected branch."""
    if step.path in extensions:
        return (extensions[step.path].spec,)
    return tools_for(step.path)


def boolean_slot(item: Prepared, extensions: Mapping[str, LocalTool]) -> str:
    """Accept a bare yes/no only when it fills the sole missing, explicitly boolean input."""
    missing = item.missing
    if missing is None:
        return ""
    for spec in specifications(item.step, extensions):
        if spec.name == missing.tool_name:
            props, required = (
                spec.input_schema.get("properties"),
                spec.input_schema.get("required"),
            )
            if isinstance(props, dict) and isinstance(required, list):
                unknown = set(required).difference(missing.known_arguments)
                if len(unknown) == 1:
                    key = unknown.pop()
                    if (
                        isinstance(key, str)
                        and isinstance(props.get(key), dict)
                        and props[key].get("type") == "boolean"
                    ):
                        return key
    return ""


async def prepare(
    router: IntentRouter,
    steps: Sequence[RouteStep],
    context: RouteContext,
    extensions: Mapping[str, LocalTool],
    *,
    pending_identity: str | None = None,
    first_call: ToolCall | None = None,
) -> list[Prepared]:
    """Resolve each proposed step against its available schema before executing any side effects."""
    prepared = []
    for index, step in enumerate(steps):
        item = Prepared(step, index)
        prepared.append(item)
        if step.path == "clarify":
            item.missing = Clarification(step.question)
            break
        if step.path == "conversation.reset":
            context = ()
            pending_identity = None
        if step.path in ("conversation.answer", "conversation.reset", "unavailable"):
            continue
        tools = specifications(step, extensions)
        if step.path == "tools.people" and pending_identity != step.path:
            tools = tuple(
                tool for tool in tools if tool.name != "informar_autor_calendario"
            )
        hints = (
            calendar_instruction()
            if step.path == "tools.calendar"
            else weather_instruction()
            if step.path == "tools.weather"
            else ""
        )
        search_date = None
        if step.path == "research.web":
            search_date = local_search_date()
            hints = (
                f"Today's date in the user's time zone is {search_date.isoformat()}. "
                "Preserve the original spelling and case of public names, identifiers and places. "
                "Keep exact numbers, units, versions and editions, including numbers written as words. "
                "Copy exact public terms to termos_exatos, with one entry per entity, number or absolute date. "
                "Keep relative date constraints verbatim in consulta and datas_relativas so the backend resolves them. "
                "Exclude incidental statements and their time references. "
                "For a quality or worth-it question about a named subject, search for reviews and ratings. "
                "Use resolved_public_subject as the subject of the requested lookup when supplied. "
                "Otherwise resolve a follow-up from recent public records or the pending question. "
                "Search broadly when the subject and goal are clear. If a detail is needed or the speaker "
                "wants to choose before searching, ask for the choice. "
                "In a clarification, keep named public subjects in known_arguments.termos_exatos "
                "and pair each spoken alternative with its self-contained public query in options."
            )
            if step.resumes_pending:
                hints += " The current utterance answers the pending search question. Combine that answer with its public subject and search."
        relevant = tuple(
            record
            for record in context
            if record.get("path") not in _PRIVATE_PATHS
            or record.get("path") == step.path
        )
        choice = (
            first_call
            if index == 0 and first_call
            else await router.select(step, tools, relevant, hints)
        )
        if isinstance(choice, Clarification):
            if not choice.question.strip():
                raise RoutingError("A missing argument needs a clarification question")
            item.missing = choice
            break
        validate_call(choice, tools)
        if choice.name == START_REGISTRATION and len(steps) > 1:
            # Registration takes over subsequent turns for the interview. Ask before
            # doing any work so a later request is never discarded silently.
            raise RegistrationAlone("Registration needs a separate request")
        if choice.name == "calendario":
            validate_calendar(choice.arguments)
        elif choice.name == "consultar_clima":
            validate_forecast(choice.arguments)
        elif search_date is not None:
            try:
                item.search = prepare_search(
                    choice.arguments, utterance=step.text, today=search_date
                )
                for record in reversed(relevant):
                    if record.get("path") == "research.web" and (
                        terms := quoted_terms(item.search.text, record.get("subjects"))
                    ):
                        item.prior_search_terms = tuple(terms)
                        break
            except ValueError as error:
                raise RoutingError(str(error)) from error
        item.call = choice
        trace("validation", (step.path,), tool=choice.name)
    return prepared


_PRIVATE_PATHS = ("tools.people", "tools.notifications", "tools.calendar")


def context_owner(path: str, owner: str) -> str:
    """Choose the ownership scope for reusable context on the selected path."""
    # Anonymous users may share public facts about weather or devices. Private records
    # need an enrolled owner. A blank speaker ID must never match an anonymous writer.
    return (owner or ":private:") if path in _PRIVATE_PATHS else ""


def record_for(
    item: Prepared, status: str, result: dict[str, object] | None = None
) -> dict[str, object]:
    """Extract compact routing evidence from the outcome without retaining a full conversation."""
    call, missing = item.call, item.missing
    name = call.name if call else missing.tool_name if missing else ""
    arguments = call.arguments if call else missing.known_arguments if missing else {}
    # Personal profile names, calendar titles, long research text and session tokens
    # stay in their owning feature. Only small, explicit values can resolve a reference.
    slots = {
        "local",
        "pais",
        "dias_a_frente",
        "acao",
        "escopo",
        "data",
        "hora",
        "room",
        "device",
        "state",
        "target",
    }
    entities = {
        key: value
        for key, value in arguments.items()
        if key in slots
        and (
            isinstance(value, (bool, int))
            or isinstance(value, str)
            and len(value) <= 120
        )
    }
    record: dict[str, object] = {
        "path": item.step.path,
        "outcome": status,
        "entities": entities,
    }
    subjects = list(item.step.entities)
    if item.step.path == "research.web":
        subjects.extend(quoted_terms(item.step.text, arguments.get("termos_exatos")))
        subjects.extend(item.prior_search_terms)
        if missing and missing.search_options:
            record["options"] = [label for label, _ in missing.search_options]
    if subjects and item.step.path not in _PRIVATE_PATHS:
        record["subjects"] = list(dict.fromkeys(subjects))
    if result and item.step.path == "tools.calendar":
        affected = result.get("affected_event")
        if isinstance(affected, dict):
            event_ref = {
                key: value
                for key, value in affected.items()
                if key in {"id", "date", "time", "title"}
                and isinstance(value, str)
                and 0 < len(value) <= 128
            }
            if event_ref:
                record["event"] = event_ref
    if result:
        outcome = {
            key: value
            for key, value in result.items()
            if key in {"status", "state", "is_on"}
            and (isinstance(value, bool) or isinstance(value, str) and len(value) <= 80)
        }
        if outcome:
            record["result"] = outcome
    if name:
        record["tool"] = name
    if missing:
        record["missing"] = missing.question
    return record
