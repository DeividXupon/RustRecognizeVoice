"""Restore exact suspended actions and consume locally verified private grants."""

import re
from collections.abc import Awaitable, Callable
from typing import cast

from xupon.bootstrap.regional import message
from xupon.conversation.requests.checkpoints import Checkpoints, restore
from xupon.conversation.requests.contracts import (
    Action,
    ContextResolution,
    Decision,
    Input,
    JsonObject,
    Policy,
    RequestContext,
    RequestError,
    StructuredIntent,
    object_value,
)
from xupon.conversation.routing.state import Lease
from xupon.conversation.tools import ToolCall
from xupon.features.people.records import AuthorizedCall
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleTurn
from xupon.storage.requests import PendingRequest, RequestJournal

PrivateContinuations = dict[str, tuple[str, RequestContext, tuple[Action, ...]]]
_CANCEL = {"cancel", "cancel that", "cancelar", "cancela", "pode cancelar"}
_CANCEL_PENDING = re.compile(
    r"^(?:cancele (?:apenas |só )?[oa] (?:pedido|solicitação) pendente|"
    r"cancel (?:only |just )?the pending request)"
    r"(?:[.!]\s+(?:não crie nem apague (?:nenhum )?evento(?: da agenda)?|"
    r"(?:do not|don't) create or delete (?:any )?(?:calendar )?events))?$"
)


def cancels_pending(choice: str, pending: PendingRequest | None) -> bool:
    """Treat a scoped cancellation as a local request control before consulting a model."""
    return bool(
        _CANCEL_PENDING.fullmatch(choice)
        or pending
        and (
            choice in _CANCEL
            or pending.payload.get("kind") == "confirm"
            and choice in {"no", "no thanks", "não", "nao", "não confirmo"}
        )
    )


async def cancel_pending(
    journal: RequestJournal, pending: PendingRequest, item: Input, lease: Lease
) -> str:
    """Close the awaiting request and associate the cancellation utterance with it."""
    context = restore(pending, item)
    await journal.attach(
        context.request_id,
        message=item.message,
        turn_key=lease.turn,
        source=item.source,
    )
    reply = message("request.cancelled", spoken=True)
    await Checkpoints(journal, context).finish(
        "cancelled", {"type": "response", "message": reply}
    )
    return reply


def notification_receipt(people: PeopleTurn | None) -> ToolCall | None:
    """Bind a bare affirmation only to the domain's exact active receipt question."""
    if (
        people is not None
        and people.question.casefold().strip(" \t.!?,") in {"sim", "yes"}
        and people.requested_notification_action() == "confirmar_recebimento"
    ):
        return ToolCall(NOTIFICATION_FUNCTION, {"acao": "confirmar_recebimento"})
    return None


def restore_steps(payload: object) -> tuple[Action, ...]:
    """Decode plan steps stored in the installation's awaiting-user checkpoint."""
    return tuple(
        Action(cast(Decision, row["decision"]), object_value(row["action"]))
        for row in cast(list[JsonObject], payload or [])
    )


def _sealed(
    request: RequestContext,
    source: str,
    call: ToolCall,
    suffix: tuple[Action, ...],
) -> tuple[RequestContext, Policy]:
    """Represent an already authorized operation without interpretation by a model."""
    request.resolutions.append(ContextResolution(request.inputs[-1].message, source))
    if not request.intents:
        request.intents.append(
            StructuredIntent(source, source, "action", (), {}, (), (), ())
        )
    head = Action(
        "execute_tool",
        {"tool": call.name, "arguments": call.arguments, "source_quote": source},
    )
    return request, Policy(
        (head, *suffix),
        {"blocking": False, "missing_required_information": []},
        (),
        {"action_risk": "low", "wrong_assumption_cost": "low"},
        "local_authorization",
    )


async def local_request(
    item: Input,
    lease: Lease,
    call: ToolCall | None,
    grant: AuthorizedCall | None,
    pending: PendingRequest | None,
    *,
    private: PrivateContinuations,
    journal: RequestJournal,
    create: Callable[[], Awaitable[RequestContext]],
) -> tuple[RequestContext, Policy | None]:
    """Bind a short confirmation or identity response to the exact action that requested it."""
    suffix: tuple[Action, ...] = ()
    if grant:
        key = grant.get("routing_continuation")
        saved = private.pop(key, None) if isinstance(key, str) else None
        if saved is None or saved[0] != lease.session:
            raise RequestError("Private continuation is stale or already consumed")
        request, suffix = saved[1:]
        request.inputs.append(item)
        source = request.inputs[0].normalized
    elif pending:
        request = restore(pending, item)
        suffix = restore_steps(pending.payload.get("remaining"))
        if pending.payload.get("kind") == "confirm":
            (stored,) = restore_steps([pending.payload["action"]])
            source = str(stored.action["source_quote"])
            call = ToolCall(
                str(stored.action["tool"]), object_value(stored.action["arguments"])
            )
        else:
            source = item.normalized
    else:
        request = await create()
        return _sealed(request, item.normalized, call, ()) if call else (request, None)
    await journal.attach(
        request.request_id,
        message=item.message,
        turn_key=lease.turn,
        source=item.source,
    )
    if call is None:
        raise RequestError("Continuation has no authorized action")
    return _sealed(request, source, call, suffix)
