"""Describe tool decisions and validate the model’s final spoken response."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from contextlib import aclosing

from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import AnswerError
from xupon.conversation.tools import ToolCall, ToolSession
from xupon.features.research.query import QUERY_LIMIT, local_search_date
from xupon.features.research.settings import ENGINE_LABELS

FUNCTION = "consultar_web"
RESPONSE_FUNCTION = "responder_ao_usuario"
RESPONSE_DECLARATION: dict[str, object] = {
    "name": RESPONSE_FUNCTION,
    "description": localized("tool_dispatch.reply_to_the_user_or_ask", spoken=True),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "tipo": {
                "type": "STRING",
                "enum": ["resposta", "esclarecimento"],
                "description": localized(
                    "tool_dispatch.use_esclarecimento_when_the_request_or", spoken=True
                ),
            },
            "texto": {
                "type": "STRING",
                "description": (
                    localized(
                        "tool_dispatch.text_to_speak_for_clarification_ask", spoken=True
                    )
                ),
            },
        },
        "required": ["tipo", "texto"],
    },
}
RESPONSE_INSTRUCTION = localized(
    "tool_dispatch.before_answering_decide_from_the_request", spoken=True
)
FINAL_INSTRUCTION = localized(
    "tool_dispatch.the_tool_has_finished_return_the", spoken=True
)


UNAVAILABLE_REPLY = localized("tool_dispatch.i_couldn_t_finish_the_web", spoken=True)
DECLARATION: dict[str, object] = {
    "name": FUNCTION,
    "description": (
        localized(
            "tool_dispatch.search_public_sources_for_current_information", spoken=True
        )
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "consulta": {
                "type": "STRING",
                "description": localized(
                    "tool_dispatch.complete_research_objective_with_only_the",
                    spoken=True,
                ),
            }
        },
        "required": ["consulta"],
    },
}
INSTRUCTION = localized(
    "tool_dispatch.use_consultar_web_when_current_public", spoken=True
)


def instruction() -> str:
    """Describe supported feature choices for the legacy tool-selection prompt."""
    return (
        INSTRUCTION
        + localized("tool_dispatch.current_local_date", spoken=True)
        + local_search_date().isoformat()
        + "."
    )


def research_summary(result: dict[str, object]) -> str:
    """Report the search engine that supplied the evidence."""
    engine = result.get("engine")
    if engine in ENGINE_LABELS.values():
        return localized("research.engine", engine=engine)
    return ""


def _query(call: ToolCall) -> str:
    """Extract the required research query from a function call."""
    arguments = call.arguments
    if (
        call.name != FUNCTION
        or set(arguments) != {"consulta"}
        or not isinstance(arguments["consulta"], str)
        or not 1 <= len(arguments["consulta"].strip()) <= QUERY_LIMIT
    ):
        raise AnswerError(
            localized("tool_dispatch.invalid_research_request_parameters", spoken=True)
        )
    return arguments["consulta"].strip()


def _response_text(call: ToolCall) -> tuple[str, bool]:
    """Decode the direct-answer tool result and its clarification flag."""
    args = call.arguments
    if (
        not isinstance(args, dict)
        or set(args) != {"tipo", "texto"}
        or args["tipo"] not in ("resposta", "esclarecimento")
        or not isinstance(args["texto"], str)
        or not args["texto"].strip()
    ):
        raise AnswerError(localized("tool_dispatch.invalid_reply", spoken=True))
    text = args["texto"].strip()
    clarify = args["tipo"] == "esclarecimento"
    if clarify and (
        len(re.findall(r"\w+", text)) > 18
        or len(text) > 180
        or "[" in text
        or "\n" in text
        or text.count("?") != 1
        or not text.endswith("?")
    ):
        raise AnswerError(localized("tool_dispatch.invalid_clarification", spoken=True))
    return text, clarify


async def _finish_tool(
    session: ToolSession, call: ToolCall, result: dict[str, object]
) -> AsyncGenerator[str, None]:
    """Attach a function response to the model session and yield its final text."""
    has_text = False
    response_call = None
    async with aclosing(
        session.finish(call, result, FINAL_INSTRUCTION, RESPONSE_DECLARATION)
    ) as stream:
        async for item in stream:
            if isinstance(item, ToolCall):
                if item.name != RESPONSE_FUNCTION:
                    raise AnswerError(
                        localized(
                            "tool_dispatch.the_model_attempted_to_use_another",
                            spoken=True,
                        )
                    )
                if has_text or response_call is not None:
                    raise AnswerError(
                        localized(
                            "tool_dispatch.the_model_returned_more_than_one",
                            spoken=True,
                        )
                    )
                response_call = item
            else:
                if response_call is not None:
                    raise AnswerError(
                        localized(
                            "tool_dispatch.the_model_mixed_reply_formats", spoken=True
                        )
                    )
                has_text = True
                yield item
    if response_call is not None:
        if not session.complete:
            raise AnswerError(
                localized("tool_dispatch.the_model_did_not_finish_its", spoken=True)
            )
        text, _ = _response_text(response_call)
        yield text
    elif not has_text:
        raise AnswerError(
            localized("tool_dispatch.the_model_returned_no_reply_after", spoken=True)
        )
