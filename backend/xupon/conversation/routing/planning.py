"""Resolve scoped intent classifications into validated steps before dispatch."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace

from xupon.conversation.routing.catalogue import validate_call
from xupon.conversation.routing.contracts import (
    IntentRouter,
    RouteContext,
    RouteStep,
    RoutingError,
    SUMMARY_FIELD,
    validate_steps,
)
from xupon.conversation.routing.state import Lease, RoutingState
from xupon.conversation.routing.steps import (
    LocalTool,
    Prepared,
    prepare,
    specifications,
)
from xupon.conversation.tools import ToolCall
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleTurn
from xupon.storage import telemetry


def ensure_available(steps: tuple[RouteStep, ...], paths: tuple[str, ...]) -> None:
    """Reject any classification step outside the paths offered for this turn."""
    if any(
        step.path
        not in (
            *paths,
            "conversation.answer",
            "conversation.reset",
            "unavailable",
            "clarify",
        )
        for step in steps
    ):
        raise RoutingError("A pending branch is unavailable")


async def plan_turn(
    router: IntentRouter,
    state: RoutingState,
    extensions: Mapping[str, LocalTool],
    text: str,
    paths: tuple[str, ...],
    lease: Lease,
    owner: str,
    people: PeopleTurn | None,
) -> tuple[list[Prepared], tuple[RouteStep, ...]]:
    """Resolve pending slots and classify new intents using only eligible compact context."""
    context: RouteContext = state.context(owner)
    steps = validate_steps(text, await router.classify(text, paths, context), paths)
    if not lease.active:
        raise asyncio.CancelledError
    identity = people.pending_identity_path() if people else None
    short_reply = text.casefold().strip(" \t.!?,") in {"yes", "no", "sim", "não", "nao"}
    pending = state.current_pending(lease)
    if pending and pending.owner and pending.owner != owner:
        identity = None
        pending = None
    if (
        identity
        and people
        and len(steps) == 1
        and steps[0].path in (identity, "needs_context")
    ):
        continuation = people.pending_identity_call()
        if continuation:
            step = RouteStep(identity, text)
            validate_call(continuation, specifications(step, {}))
            rest = (
                pending.tail if pending and pending.record["path"] == identity else ()
            )
            ensure_available(rest, paths)
            if not rest:
                state.take_pending(lease)
                return [Prepared(step, 0, continuation)], (step,)
            cached = pending.prepared if pending else ()
            plan = cached or await prepare(router, rest, (), extensions)
            ready = [replace(item, index=i + 1) for i, item in enumerate(plan)]
            state.take_pending(lease)
            return [Prepared(step, 0, continuation), *ready], (step, *rest)
    if short_reply:
        # Receipt questions originate in the notification workflow. Ownership and
        # the scheduled receipt are checked again by that feature on execution.
        if (
            people
            and state.current_pending(lease) is None
            and len(steps) == 1
            and steps[0].path in ("tools.notifications", "needs_context")
            and people.requested_notification_action() == "confirmar_recebimento"
        ):
            step = RouteStep("tools.notifications", text)
            return [
                Prepared(
                    step,
                    0,
                    ToolCall(NOTIFICATION_FUNCTION, {"acao": "confirmar_recebimento"}),
                )
            ], (step,)
        if (
            not pending
            or not pending.boolean_slot
            or len(steps) != 1
            or steps[0].path not in (pending.record["path"], "needs_context")
        ):
            raise RoutingError("A bare reply requires an outstanding boolean question")
        step = RouteStep(str(pending.record["path"]), text)
        ensure_available((step, *pending.tail), paths)
        args = dict(pending.known_arguments)
        args[pending.boolean_slot] = text.casefold().strip(" \t.!?,") in ("yes", "sim")
        call = ToolCall(str(pending.record["tool"]), args)
        validate_call(call, specifications(step, extensions))
        ready = await prepare(router, pending.tail, (), extensions)
        for item in ready:
            item.index += 1
        state.take_pending(lease)
        return [Prepared(step, 0, call), *ready], (step, *pending.tail)
    if steps[0].path == "needs_context":
        if identity and state.limit:
            records: list[Mapping[str, object]] = list(context)
            records.append(
                {"path": identity, "outcome": "pending", "missing": "speaker name"}
            )
            context = records[-state.limit :]
        summary = state.session_summary(lease, owner)
        if summary:
            context = (*context, {SUMMARY_FIELD: summary})
        if context:
            result = await router.classify(text, paths, context)
            if summary:
                telemetry.log(
                    "routing",
                    "info",
                    "routing_summary_sent",
                    "Session summary supplied to the intent router.",
                    telemetry.turn.get(),
                )
            steps = validate_steps(text, result, paths)
        if steps[0].path == "needs_context":
            raise RoutingError("The referent is unresolved")
    if not lease.active:
        raise asyncio.CancelledError
    pending = state.current_pending(lease)
    if (
        context
        and pending
        and steps[0].resumes_pending
        and (not pending.owner or pending.owner == owner)
        and (
            steps[0].path == pending.record["path"]
            or pending.record["path"] == "clarify"
        )
        and len(steps) == 1
    ):
        # Earlier successful steps are deliberately absent. Only unstarted work
        # following the pending question may follow its answer.
        steps = (*steps, *pending.tail)
    # Capability settings may change while a clarification is pending.
    ensure_available(steps, paths)
    ready = await prepare(router, steps, context, extensions, pending_identity=identity)
    state.take_pending(lease)
    return ready, steps
