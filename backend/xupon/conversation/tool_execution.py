"""Execute a validated conversation tool and publish its progress and result."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from xupon.bootstrap.regional import message as localized, regional
from xupon.conversation.ports import AnswerError
from xupon.conversation.tools import ToolActor, ToolCall, ToolServices
from xupon.features.calendar.events import (
    CalendarError,
    validate_arguments as validate_calendar,
)
from xupon.features.calendar.service import spoken_result as calendar_spoken_result
from xupon.features.media_control.service import GAMES, PlayTVError
from xupon.features.people.profiles import PeopleError
from xupon.features.people.workflow import AUTHOR_FUNCTION, NOTIFICATION_FUNCTION
from xupon.features.weather.forecast import WeatherError, validate_arguments

from xupon.conversation.tool_prompts import (
    RESPONSE_FUNCTION,
    UNAVAILABLE_REPLY,
    _query,
    research_summary,
    _response_text,
)


async def execute_call(
    services: ToolServices,
    call: ToolCall,
    render: Callable[[ToolCall, dict[str, object]], AsyncGenerator[str, None]],
    *,
    conversation_id: str | None = None,
    on_intent: Callable[[str], None] | None = None,
    people: ToolActor | None = None,
    notification_permitted: bool = False,
    routed: bool = False,
) -> AsyncGenerator[str | dict[str, object], None]:
    """Validate feature arguments, execute one selected tool and yield progress and a grounded response."""
    from xupon.features.research.errors import ResearchError

    play, research, weather, calendar = (
        services.play_tv,
        services.research,
        services.weather,
        services.calendar,
    )
    author = None
    if call.name == NOTIFICATION_FUNCTION:
        if not people:
            raise AnswerError(
                localized(
                    "tool_dispatch.notifications_are_unavailable_for_this_turn",
                    spoken=True,
                )
            )
        arguments = call.arguments
        action = arguments.get("acao") if isinstance(arguments, dict) else None
        if not action or (
            not routed
            and not notification_permitted
            and action != people.requested_notification_action()
        ):
            if on_intent:
                on_intent("clarify")
            yield localized("tool_dispatch.what_would_you_like_to_do", spoken=True)
            return
        show_settings = action != "confirmar_recebimento"
        if show_settings:
            yield dict(
                event="ntfy",
                phase="searching",
                message=localized("tool_dispatch.updating_notifications"),
                data=people.settings_snapshot(),
            )
        try:
            reply = (
                await people.notification(arguments, routed=True)
                if routed
                else await people.notification(arguments)
            )
        except (PeopleError, OSError):
            if show_settings:
                yield dict(
                    event="ntfy",
                    phase="error",
                    message=localized("tool_dispatch.unable_to_update_notifications"),
                    data=None,
                )
            raise
        if show_settings:
            yield dict(
                event="ntfy",
                phase="done",
                message=reply,
                data=people.settings_snapshot(),
            )
        if on_intent:
            on_intent("clarify" if reply.endswith("?") else "answer")
        yield reply
        return
    if call.name == AUTHOR_FUNCTION:
        if not people:
            raise AnswerError(
                localized(
                    "tool_dispatch.event_authorship_identification_is_unavailable_for",
                    spoken=True,
                )
            )
        args, author, reply = people.supply_author(call.arguments)
        if reply:
            people.identity_prompt(reply)
            if on_intent:
                on_intent("clarify")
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
            raise AnswerError(
                localized(
                    "tool_dispatch.the_calendar_is_unavailable_for_this", spoken=True
                )
            )
        try:
            command = validate_calendar(call.arguments)
        except CalendarError as error:
            raise AnswerError(str(error)) from error
        args = dict(command)
        creating = command["acao"] in ("criar", "criar_lote")
        removing = command["acao"] in ("remover", "remover_todos")
        if (creating or removing) and people and author is None:
            author, reply = people.guard_calendar(args)
            if reply:
                if on_intent:
                    on_intent("clarify")
                yield reply
                return
        if author and people:
            people.require_access(author, "calendario", args)
        if on_intent:
            on_intent("tool")
        yield dict(
            event="calendar",
            phase="searching",
            message=localized("tool_dispatch.opening_calendar"),
        )
        try:
            if author:
                calendar_result = await calendar.execute(
                    args, author={"id": author["id"], "name": author["name"]}
                )
            else:
                calendar_result = await calendar.execute(args)
        except CalendarError as error:
            yield dict(event="calendar", phase="error", message=str(error))
            yield str(error)
            return
        status = calendar_result.get("status")
        if status in ("ambiguous", "not_found") and on_intent:
            on_intent("clarify")
        message = {
            "deleted": localized("tool_dispatch.event_removed"),
            "view": localized("tool_dispatch.calendar_viewed"),
            "batch_created": localized(
                "tool_dispatch.batch_created_already_existed",
                value=calendar_result.get("created_count", 0),
                value2=calendar_result.get("existing_count", 0),
            ),
            "deleted_many": localized(
                "tool_dispatch.events_removed",
                value=calendar_result.get("removed_count", 0),
            ),
            "empty_scope": localized("tool_dispatch.no_events_to_remove"),
            "ambiguous": localized("tool_dispatch.which_event_would_you_like_to"),
            "not_owned": localized("tool_dispatch.this_event_belongs_to_someone_else"),
            "unowned": localized("tool_dispatch.this_event_has_no_recorded_owner"),
            "not_found": localized(
                "tool_dispatch.no_matching_event_nothing_was_removed"
            ),
        }.get(str(status))
        if message is None:
            message = (
                localized("tool_dispatch.event_saved")
                if calendar_result["created"]
                else localized("tool_dispatch.this_event_is_already_on_the")
                if calendar_result["event_id"]
                else ""
            )
        try:
            reply = calendar_spoken_result(calendar_result)
        except CalendarError as error:
            raise AnswerError(str(error)) from error
        if (creating or removing) and people and author:
            people.calendar_committed()
        yield dict(
            event="calendar", phase="done", message=message, data=calendar_result
        )
        yield reply
        if creating and people and author:
            try:
                if calendar_result.get("created"):
                    setup = await people.after_creation(author)
                    if setup:
                        yield "\n\n" + setup
            except (PeopleError, OSError):
                yield localized(
                    "tool_dispatch.the_event_is_saved_but_notification", spoken=True
                )
        return
    if call.name == "consultar_clima":
        if weather is None:
            raise AnswerError(
                localized(
                    "tool_dispatch.weather_is_unavailable_for_this_turn", spoken=True
                )
            )
        args = call.arguments
        try:
            city, _, _ = validate_arguments(args)
        except WeatherError as error:
            raise AnswerError(str(error)) from error
        if on_intent:
            on_intent("tool")
        yield dict(
            event="weather",
            phase="searching",
            message=(
                localized("weather.searching", city=city or regional().weather_location)
                if city or regional().weather_location
                else localized("weather.searching_unspecified")
            ),
        )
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
        if (
            play is None
            or set(args) != {"jogo", "destino"}
            or not isinstance(args["jogo"], str)
            or args["jogo"] not in GAMES
            or not isinstance(args["destino"], str)
            or args["destino"] not in ("tv", "pc")
        ):
            raise AnswerError(
                localized("tool_dispatch.the_play_tv_request_contained_an", spoken=True)
            )
        game = args["jogo"]
        if on_intent:
            on_intent("tool")
        yield dict(
            event="research",
            tool="play_tv",
            phase="searching",
            query=game,
            message=localized("tool_dispatch.preparing_the_game_with_play_tv"),
            sources=[],
        )
        try:
            context = {"conversation_id": conversation_id} if conversation_id else {}
            result = await play.execute(game, destination=args["destino"], **context)
        except PlayTVError as error:
            result = dict(status="error", message=str(error))
        except Exception:
            result = dict(
                status="error",
                message=localized("tool_dispatch.unable_to_prepare_the_game_check"),
            )
        phase = (
            "done"
            if result.get("status")
            in ("started", "starting", "already_running", "checked")
            else "error"
        )
        yield dict(
            event="research",
            tool="play_tv",
            phase=phase,
            query=game,
            message=result.get("message", ""),
            sources=[],
        )
        async with aclosing(render(call, result)) as stream:
            async for text in stream:
                yield text
        return
    if research is None:
        raise AnswerError(localized("tool_dispatch.research_is_disabled", spoken=True))
    query = _query(call)
    if on_intent:
        on_intent("tool")
    yield {
        "event": "research",
        "phase": "searching",
        "query": query,
        "message": localized(
            "tool_dispatch.searching_the_web_with_opencode", spoken=True
        ),
        "sources": [],
    }
    try:
        context = {"conversation_id": conversation_id} if conversation_id else {}
        result = await research.search(query, **context)
    except ResearchError as error:
        result = {"error": str(error), "text": "", "sources": []}
        yield {
            "event": "research",
            "phase": "error",
            "query": query,
            "message": str(error),
            "sources": [],
        }
    except Exception:
        message = localized(
            "tool_dispatch.unable_to_complete_the_web_search", spoken=True
        )
        result = {"error": message, "text": "", "sources": []}
        yield {
            "event": "research",
            "phase": "error",
            "query": query,
            "message": message,
            "sources": [],
        }
    else:
        yield {
            "event": "research",
            "phase": "done",
            "query": query,
            "message": research_summary(result),
            "sources": result.get("sources", []),
        }

    if "error" in result:
        # Keep the technical diagnostic in the panel and report unavailable research aloud when no
        # source supports the answer.
        yield UNAVAILABLE_REPLY
        return

    async with aclosing(
        render(
            call, {"text": result.get("text", ""), "sources": result.get("sources", [])}
        )
    ) as stream:
        async for text in stream:
            yield text
