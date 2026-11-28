"""Validate model tool requests, coordinate feature calls and return results to the active conversation."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from datetime import datetime, timezone

from xupon.bootstrap.regional import message as localized, regional
from xupon.conversation.ports import AnswerError
from xupon.conversation.tools import ToolActor, ToolCall, ToolServices, ToolSession
from xupon.features.calendar.events import CalendarError, validate_arguments as validate_calendar
from xupon.features.calendar.service import (
    DECLARATION as CALENDAR_DECLARATION, instruction as calendar_instruction, spoken_result as calendar_spoken_result)
from xupon.features.media_control.service import GAMES, PlayTVError
from xupon.features.people.profiles import PeopleError
from xupon.features.people.workflow import AUTHOR_FUNCTION, NOTIFICATION_FUNCTION, PeopleTurn
from xupon.features.weather.forecast import (
    DECLARATION as WEATHER_DECLARATION, WeatherError, instruction as weather_instruction, validate_arguments)

FUNCTION = "consultar_web"
RESPONSE_FUNCTION = "responder_ao_usuario"
RESPONSE_DECLARATION: dict[str, object] = {
    "name": RESPONSE_FUNCTION,
    "description": localized("tool_dispatch.reply_to_the_user_or_ask", spoken=True),
    "parameters": {"type": "OBJECT", "properties": {
        "tipo": {"type": "STRING", "enum": ["resposta", "esclarecimento"],
                 "description": localized("tool_dispatch.use_esclarecimento_when_the_request_or", spoken=True)},
        "texto": {"type": "STRING", "description": (
            localized("tool_dispatch.text_to_speak_for_clarification_ask", spoken=True))}},
        "required": ["tipo", "texto"]},
}
RESPONSE_INSTRUCTION = (
    localized("tool_dispatch.before_answering_decide_from_the_request", spoken=True)
)
FINAL_INSTRUCTION = (
    localized("tool_dispatch.the_tool_has_finished_return_the", spoken=True)
)


UNAVAILABLE_REPLY = localized("tool_dispatch.i_couldn_t_finish_the_web", spoken=True)
DECLARATION: dict[str, object] = {
    "name": FUNCTION,
    "description": (
        localized("tool_dispatch.search_public_sources_for_current_information", spoken=True)
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {"consulta": {
            "type": "STRING",
            "description": localized("tool_dispatch.complete_research_objective_with_only_the", spoken=True),
        }},
        "required": ["consulta"],
    },
}
PLAY_DECLARATION: dict[str, object] = {
    "name": "play_tv",
    "description": localized("tool_dispatch.launch_a_configured_game_on_windows", spoken=True),
    "parameters": {"type": "OBJECT", "properties": {
        "jogo": {"type": "STRING", "enum": list(GAMES), "description": (
            localized("tool_dispatch.ocarina_classico_uses_ship_of_harkinian", spoken=True))},
        "destino": {"type": "STRING", "enum": ["tv", "pc"], "description": localized("tool_dispatch.use_tv_for_moonlight_on_tv", spoken=True)}},
        "required": ["jogo", "destino"]},
}
PLAY_INSTRUCTION = (
    localized("tool_dispatch.use_play_tv_only_for_an", spoken=True)
)
INSTRUCTION = (
    localized("tool_dispatch.use_consultar_web_when_current_public", spoken=True)
)


def instruction() -> str:
    """Describe supported feature choices for the legacy tool-selection prompt."""
    return INSTRUCTION + localized("tool_dispatch.current_utc_date", spoken=True) + datetime.now(timezone.utc).date().isoformat() + "."


def research_summary(result: dict[str, object]) -> str:
    """Summarize model selection for the dashboard while keeping operational details out of speech."""
    model = result.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"opencode/[a-zA-Z0-9._:-]{1,120}", model):
        return ""
    kind = localized("research.free") if result.get("free_model") is True else localized("research.fallback")
    attempts = result.get("attempts", [])
    count = sum(isinstance(attempt, dict) and bool(attempt.get("model"))
                and attempt.get("status") != "skipped_deadline"
                for attempt in attempts) if isinstance(attempts, list) else 0
    message = localized("tool_dispatch.model", spoken=True, model=model, kind=kind)
    if count:
        message += f" · {count} " + (localized("research.attempt") if count == 1 else localized("research.attempts"))
    if result.get("catalog_issue"):
        message += localized("tool_dispatch.free_model_catalog_unavailable", spoken=True)
    return message


def _query(call: ToolCall) -> str:
    """Extract the required research query from a function call."""
    arguments = call.arguments
    if (call.name != FUNCTION or set(arguments) != {"consulta"} or not isinstance(arguments["consulta"], str)
            or not 1 <= len(arguments["consulta"].strip()) <= 1200):
        raise AnswerError(localized("tool_dispatch.invalid_research_request_parameters", spoken=True))
    return arguments["consulta"].strip()


async def stream_with_research(
    services: ToolServices, session: ToolSession, conversation_id: str | None = None,
    on_intent: Callable[[str], None] | None = None, allow_external: bool = True,
    people: PeopleTurn | None = None,
) -> AsyncGenerator[str | dict[str, object], None]:
    """Resolve one tool decision and stream only the owning feature's progress and grounded reply."""
    play = services.play_tv if allow_external else None
    research = services.research if allow_external else None
    weather = services.weather if allow_external else None
    calendar = services.calendar if allow_external else None
    declarations = (([DECLARATION] if research is not None else [])
                    + ([PLAY_DECLARATION] if play is not None else [])
                    + ([WEATHER_DECLARATION] if weather is not None else [])
                    + ([CALENDAR_DECLARATION] if calendar is not None else [])
                    + (people.declarations() if people and allow_external else []) + [RESPONSE_DECLARATION])
    instructions = [(instruction() if research is not None else "")
                    + (PLAY_INSTRUCTION if play is not None else "")
                    + (weather_instruction() if weather is not None else "")
                    + (calendar_instruction() if calendar is not None else "") + RESPONSE_INSTRUCTION]
    calendar_context = getattr(calendar, "routing_context", None)
    if callable(calendar_context):
        instructions.append(calendar_context())
    identity_reply = (people.identity_reply_name() if people and allow_external
                      and people.state().get('calendar_request') else None)
    notification_reply = people.notification_identity_call() if people and allow_external else None
    # An identity reply resumes the stored operation. Re-running tool selection could choose a
    # different tool or event.
    authorized = people.authorized_call if people else None
    if authorized:
        call = ToolCall(authorized["name"], authorized["args"], authorized.get("id"))
    elif notification_reply:
        call = ToolCall(NOTIFICATION_FUNCTION, notification_reply)
    elif identity_reply:
        call = ToolCall(AUTHOR_FUNCTION, {"nome": identity_reply})
    else:
        limit = 4096 if calendar is not None else None
        decision = await session.decide(instructions, declarations, limit)
        if decision.complete and len(decision.calls) > 1:
            instructions.append(
                localized("tool_dispatch.the_previous_decision_selected_multiple_functions", spoken=True)
            )
            decision = await session.decide(instructions, declarations, limit)
        if not decision.calls:
            if not decision.text:
                raise AnswerError(localized("tool_dispatch.the_model_returned_no_text_answer", spoken=True))
            for text in decision.text:
                yield text
            return
        if not decision.complete or len(decision.calls) != 1:
            raise AnswerError(localized("tool_dispatch.a_single_tool_could_not_be", spoken=True))
        call = decision.calls[0]
    async def render(selected: ToolCall, result: dict[str, object]) -> AsyncGenerator[str, None]:
        """Stream the final wording for a selected tool and its result."""
        async with aclosing(_finish_tool(session, selected, result)) as stream:
            async for chunk in stream:
                yield chunk
    async with aclosing(execute_call(
        services if allow_external else ToolServices(), call, render, conversation_id=conversation_id, on_intent=on_intent,
        people=people if allow_external else None, notification_permitted=bool(authorized or notification_reply),
    )) as output:
        async for item in output:
            yield item


async def execute_call(services: ToolServices, call: ToolCall,
                       render: Callable[[ToolCall, dict[str, object]], AsyncGenerator[str, None]], *,
                       conversation_id: str | None = None, on_intent: Callable[[str], None] | None = None,
                       people: ToolActor | None = None, notification_permitted: bool = False,
                       routed: bool = False) -> AsyncGenerator[str | dict[str, object], None]:
    """Validate feature arguments, execute one selected tool and yield progress and a grounded response."""
    from xupon.features.research.errors import ResearchError

    play, research, weather, calendar = services.play_tv, services.research, services.weather, services.calendar
    author = None
    if call.name == NOTIFICATION_FUNCTION:
        if not people:
            raise AnswerError(localized("tool_dispatch.notifications_are_unavailable_for_this_turn", spoken=True))
        arguments = call.arguments
        action = arguments.get('acao') if isinstance(arguments, dict) else None
        if not action or (not routed and not notification_permitted and action != people.requested_notification_action()):
            if on_intent:
                on_intent('clarify')
            yield localized("tool_dispatch.what_would_you_like_to_do", spoken=True)
            return
        show_settings = action != 'confirmar_recebimento'
        if show_settings:
            yield dict(event='ntfy', phase='searching', message=localized("tool_dispatch.updating_notifications"), data=people.settings_snapshot())
        try:
            reply = await people.notification(arguments, routed=True) if routed else await people.notification(arguments)
        except (PeopleError, OSError):
            if show_settings:
                yield dict(event='ntfy', phase='error', message=localized("tool_dispatch.unable_to_update_notifications"), data=None)
            raise
        if show_settings:
            yield dict(event='ntfy', phase='done', message=reply, data=people.settings_snapshot())
        if on_intent:
            on_intent('clarify' if reply.endswith('?') else 'answer')
        yield reply
        return
    if call.name == AUTHOR_FUNCTION:
        if not people:
            raise AnswerError(localized("tool_dispatch.event_authorship_identification_is_unavailable_for", spoken=True))
        args, author, reply = people.supply_author(call.arguments)
        if reply:
            people.identity_prompt(reply)
            if on_intent:
                on_intent('clarify')
            yield reply
            return
        assert args is not None
        call = ToolCall("calendario", args)
    if call.name == RESPONSE_FUNCTION:
        text, clarify = _response_text(call)
        if on_intent:
            on_intent("clarify" if clarify else "answer")
        yield text
        return
    if call.name == "calendario":
        if calendar is None:
            raise AnswerError(localized("tool_dispatch.the_calendar_is_unavailable_for_this", spoken=True))
        try:
            command = validate_calendar(call.arguments)
        except CalendarError as error:
            raise AnswerError(str(error)) from error
        args = dict(command)
        creating = command['acao'] in ('criar', 'criar_lote')
        removing = command['acao'] in ('remover', 'remover_todos')
        if (creating or removing) and people and author is None:
            author, reply = people.guard_calendar(args)
            if reply:
                if on_intent:
                    on_intent('clarify')
                yield reply
                return
        if author and people:
            people.require_access(author, 'calendario', args)
        if on_intent:
            on_intent("tool")
        yield dict(event="calendar", phase="searching", message=localized("tool_dispatch.opening_calendar"))
        try:
            if author:
                calendar_result = await calendar.execute(args, author={'id': author['id'], 'name': author['name']})
            else:
                calendar_result = await calendar.execute(args)
        except CalendarError as error:
            yield dict(event="calendar", phase="error", message=str(error))
            yield str(error)
            return
        status = calendar_result.get("status")
        if status in ("ambiguous", "not_found") and on_intent:
            on_intent("clarify")
        message = {"deleted": localized("tool_dispatch.event_removed"), "view": localized("tool_dispatch.calendar_viewed"),
                   "batch_created": localized("tool_dispatch.batch_created_already_existed", value=calendar_result.get('created_count', 0), value2=calendar_result.get('existing_count', 0)),
                   "deleted_many": localized("tool_dispatch.events_removed", value=calendar_result.get('removed_count', 0)),
                   "empty_scope": localized("tool_dispatch.no_events_to_remove"),
                   "ambiguous": localized("tool_dispatch.which_event_would_you_like_to"),
                   "not_owned": localized("tool_dispatch.this_event_belongs_to_someone_else"),
                   "unowned": localized("tool_dispatch.this_event_has_no_recorded_owner"),
                   "not_found": localized("tool_dispatch.no_matching_event_nothing_was_removed")}.get(str(status))
        if message is None:
            message = localized("tool_dispatch.event_saved") if calendar_result["created"] else localized("tool_dispatch.this_event_is_already_on_the") if calendar_result["event_id"] else ""
        try:
            reply = calendar_spoken_result(calendar_result)
        except CalendarError as error:
            raise AnswerError(str(error)) from error
        if (creating or removing) and people and author:
            people.calendar_committed()
        yield dict(event="calendar", phase="done", message=message, data=calendar_result)
        yield reply
        if creating and people and author:
            try:
                if calendar_result.get('created'):
                    setup = await people.after_creation(author)
                    if setup:
                        yield '\n\n' + setup
            except (PeopleError, OSError):
                yield localized("tool_dispatch.the_event_is_saved_but_notification", spoken=True)
        return
    if call.name == "consultar_clima":
        if weather is None:
            raise AnswerError(localized("tool_dispatch.weather_is_unavailable_for_this_turn", spoken=True))
        args = call.arguments
        try:
            city, _, _ = validate_arguments(args)
        except WeatherError as error:
            raise AnswerError(str(error)) from error
        if on_intent:
            on_intent("tool")
        yield dict(event="weather", phase="searching", message=(localized("weather.searching", city=city or regional().weather_location)
                       if city or regional().weather_location else localized("weather.searching_unspecified")))
        try:
            result = await weather.forecast(args)
        except WeatherError as error:
            yield dict(event="weather", phase="error", message=str(error))
            yield str(error)
            return
        yield dict(event="weather", phase="done", message="", data=result)
        async with aclosing(render(call, result)) as stream:
            async for text in stream:
                yield text
        return
    if call.name == "play_tv":
        args = call.arguments
        if (play is None or set(args) != {"jogo", "destino"} or not isinstance(args["jogo"], str)
                or args["jogo"] not in GAMES or not isinstance(args["destino"], str)
                or args["destino"] not in ("tv", "pc")):
            raise AnswerError(localized("tool_dispatch.the_play_tv_request_contained_an", spoken=True))
        game = args["jogo"]
        if on_intent:
            on_intent("tool")
        yield dict(event="research", tool="play_tv", phase="searching", query=game,
                   message=localized("tool_dispatch.preparing_the_game_with_play_tv"), sources=[])
        try:
            context = {"conversation_id": conversation_id} if conversation_id else {}
            result = await play.execute(game, destination=args["destino"], **context)
        except PlayTVError as error:
            result = dict(status="error", message=str(error))
        except Exception:
            result = dict(status="error", message=localized("tool_dispatch.unable_to_prepare_the_game_check"))
        phase = "done" if result.get("status") in ("started", "starting", "already_running", "checked") else "error"
        yield dict(event="research", tool="play_tv", phase=phase, query=game,
                   message=result.get("message", ""), sources=[])
        async with aclosing(render(call, result)) as stream:
            async for text in stream:
                yield text
        return
    if research is None:
        raise AnswerError(localized("tool_dispatch.research_is_disabled", spoken=True))
    query = _query(call)
    if on_intent:
        on_intent("tool")
    yield {"event": "research", "phase": "searching", "query": query,
           "message": localized("tool_dispatch.searching_the_web_with_opencode", spoken=True), "sources": []}
    try:
        context = {"conversation_id": conversation_id} if conversation_id else {}
        result = await research.search(query, **context)
    except ResearchError as error:
        result = {"error": str(error), "text": "", "sources": []}
        yield {"event": "research", "phase": "error", "query": query,
               "message": str(error), "sources": []}
    except Exception:
        message = localized("tool_dispatch.unable_to_complete_the_web_search", spoken=True)
        result = {"error": message, "text": "", "sources": []}
        yield {"event": "research", "phase": "error", "query": query,
               "message": message, "sources": []}
    else:
        yield {"event": "research", "phase": "done", "query": query,
               "message": research_summary(result), "sources": result.get("sources", [])}

    if "error" in result:
        # Keep the technical diagnostic in the panel and report unavailable research aloud when no
        # source supports the answer.
        yield UNAVAILABLE_REPLY
        return

    async with aclosing(render(call, {"text": result.get("text", ""), "sources": result.get("sources", [])})) as stream:
        async for text in stream:
            yield text


def _response_text(call: ToolCall) -> tuple[str, bool]:
    """Decode the direct-answer tool result and its clarification flag."""
    args = call.arguments
    if (not isinstance(args, dict) or set(args) != {"tipo", "texto"}
            or args["tipo"] not in ("resposta", "esclarecimento")
            or not isinstance(args["texto"], str) or not args["texto"].strip()):
        raise AnswerError(localized("tool_dispatch.gemini_did_not_complete_the_response", spoken=True))
    text = args["texto"].strip()
    clarify = args["tipo"] == "esclarecimento"
    if clarify and (len(re.findall(r"\w+", text)) > 18 or len(text) > 180
                    or "[" in text or "\n" in text or text.count("?") != 1
                    or not text.endswith("?")):
        raise AnswerError(localized("tool_dispatch.gemini_did_not_produce_a_short", spoken=True))
    return text, clarify


async def _finish_tool(session: ToolSession, call: ToolCall, result: dict[str, object]) -> AsyncGenerator[str, None]:
    """Attach a function response to the model session and yield its final text."""
    has_text = False
    response_call = None
    async with aclosing(session.finish(call, result, FINAL_INSTRUCTION, RESPONSE_DECLARATION)) as stream:
        async for item in stream:
            if isinstance(item, ToolCall):
                if item.name != RESPONSE_FUNCTION:
                    raise AnswerError(localized("tool_dispatch.the_model_attempted_to_use_another", spoken=True))
                if has_text or response_call is not None:
                    raise AnswerError(localized("tool_dispatch.the_model_returned_more_than_one", spoken=True))
                response_call = item
            else:
                if response_call is not None:
                    raise AnswerError(localized("tool_dispatch.the_model_mixed_reply_formats", spoken=True))
                has_text = True
                yield item
    if response_call is not None:
        if not session.complete:
            raise AnswerError(localized("tool_dispatch.the_model_did_not_finish_its", spoken=True))
        text, _ = _response_text(response_call)
        yield text
    elif not has_text:
        raise AnswerError(localized("tool_dispatch.the_model_returned_no_reply_after", spoken=True))
