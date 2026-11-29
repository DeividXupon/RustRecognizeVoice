"""Validate model tool requests, coordinate feature calls and return results to the active conversation."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import AnswerError
from xupon.conversation.tool_execution import execute_call as execute_call
from xupon.conversation.tool_prompts import (
    DECLARATION,
    RESPONSE_DECLARATION,
    RESPONSE_INSTRUCTION,
    _finish_tool,
    instruction,
)
from xupon.conversation.tool_prompts import (
    FUNCTION as FUNCTION,
)
from xupon.conversation.tool_prompts import (
    RESPONSE_FUNCTION as RESPONSE_FUNCTION,
)
from xupon.conversation.tool_prompts import (
    _response_text as _response_text,
)
from xupon.conversation.tools import ToolCall, ToolServices, ToolSession
from xupon.features.calendar.service import (
    declaration as calendar_declaration,
)
from xupon.features.calendar.service import (
    instruction as calendar_instruction,
)
from xupon.features.people.workflow import (
    AUTHOR_FUNCTION,
    NOTIFICATION_FUNCTION,
    PeopleTurn,
)
from xupon.features.weather.forecast import (
    DECLARATION as WEATHER_DECLARATION,
)
from xupon.features.weather.forecast import (
    instruction as weather_instruction,
)


async def stream_with_research(
    services: ToolServices,
    session: ToolSession,
    conversation_id: str | None = None,
    on_intent: Callable[[str], None] | None = None,
    allow_external: bool = True,
    people: PeopleTurn | None = None,
) -> AsyncGenerator[str | dict[str, object], None]:
    """Resolve one tool decision and stream only the owning feature's progress and grounded reply."""
    research = services.research if allow_external else None
    weather = services.weather if allow_external else None
    calendar = services.calendar if allow_external else None
    declarations = (
        ([DECLARATION] if research is not None else [])
        + ([WEATHER_DECLARATION] if weather is not None else [])
        + ([calendar_declaration()] if calendar is not None else [])
        + (people.declarations() if people and allow_external else [])
        + [RESPONSE_DECLARATION]
    )
    instructions = [
        (instruction() if research is not None else "")
        + (weather_instruction() if weather is not None else "")
        + (calendar_instruction() if calendar is not None else "")
        + RESPONSE_INSTRUCTION
    ]
    calendar_context = getattr(calendar, "routing_context", None)
    if callable(calendar_context):
        instructions.append(calendar_context())
    identity_reply = (
        people.identity_reply_name()
        if people and allow_external and people.state().get("calendar_request")
        else None
    )
    notification_reply = (
        people.notification_identity_call() if people and allow_external else None
    )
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
                localized(
                    "tool_dispatch.the_previous_decision_selected_multiple_functions",
                    spoken=True,
                )
            )
            decision = await session.decide(instructions, declarations, limit)
        if not decision.calls:
            if not decision.text:
                raise AnswerError(
                    localized(
                        "tool_dispatch.the_model_returned_no_text_answer", spoken=True
                    )
                )
            for text in decision.text:
                yield text
            return
        if not decision.complete or len(decision.calls) != 1:
            raise AnswerError(
                localized("tool_dispatch.a_single_tool_could_not_be", spoken=True)
            )
        call = decision.calls[0]

    async def render(
        selected: ToolCall, result: dict[str, object]
    ) -> AsyncGenerator[str, None]:
        """Stream the final wording for a selected tool and its result."""
        async with aclosing(_finish_tool(session, selected, result)) as stream:
            async for chunk in stream:
                yield chunk

    async with aclosing(
        execute_call(
            services if allow_external else ToolServices(),
            call,
            render,
            conversation_id=conversation_id,
            on_intent=on_intent,
            people=people if allow_external else None,
            notification_permitted=bool(authorized or notification_reply),
        )
    ) as output:
        async for item in output:
            yield item
