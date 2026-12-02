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
from xupon.conversation.routing.recovery import (
    READ_ONLY_PATHS,
    TranscriptRecoveryRouter,
    can_recover,
)
from xupon.conversation.routing.state import Lease, Pending, RoutingState
from xupon.conversation.routing.steps import (
    LocalTool,
    Prepared,
    prepare,
    specifications,
)
from xupon.conversation.tools import ToolCall
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleTurn
from xupon.storage import telemetry
from xupon.storage.routing_trace import trace

RECOVERY_TIMEOUT_SECONDS = 8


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


def append_pending_tail(
    steps: tuple[RouteStep, ...],
    context: RouteContext,
    pending: Pending | None,
    owner: str,
) -> tuple[RouteStep, ...]:
    """Keep unstarted work with an explicit answer from the owner of a pending slot."""
    if (
        context
        and pending
        and len(steps) == 1
        and steps[0].resumes_pending
        and (not pending.owner or pending.owner == owner)
        and pending.record.get("path") in (steps[0].path, "clarify")
    ):
        return (*steps, *pending.tail)
    return steps


def selected_search_call(text: str, pending: Pending, owner: str) -> ToolCall | None:
    """Bind an exact choice to the public query offered to this speaker, ignoring ambiguous labels."""
    if pending.owner != owner or pending.record.get("path") != "research.web":
        return None
    answer = text.strip().rstrip(".!?").strip().casefold()
    matches = [
        query
        for label, query in pending.search_options
        if label.strip().casefold() == answer
    ]
    return (
        ToolCall("consultar_web", {"consulta": matches[0]})
        if len(matches) == 1
        else None
    )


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
    """Prepare new intents and pending slots without consuming them before execution."""
    context: RouteContext = state.context(owner)
    identity = people.pending_identity_path() if people else None
    short_reply = text.casefold().strip(" \t.!?,") in {"yes", "no", "sim", "não", "nao"}
    pending = state.current_pending(lease)
    if pending and pending.owner and pending.owner != owner:
        identity = None
        pending = None
    selected = None
    if context and pending and not short_reply and "research.web" in paths:
        selected = selected_search_call(text, pending, owner)
    steps: tuple[RouteStep, ...]
    if selected:
        steps = (RouteStep("research.web", text, resumes_pending=True),)
    else:
        steps = validate_steps(text, await router.classify(text, paths, context), paths)
    if not lease.active:
        raise asyncio.CancelledError
    trace("decision", (step.path for step in steps))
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
                return [Prepared(step, 0, continuation)], (step,)
            cached = pending.prepared if pending else ()
            plan = cached or await prepare(router, rest, (), extensions)
            ready = [replace(item, index=i + 1) for i, item in enumerate(plan)]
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
            trace("context_retry")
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
            if lease.active:
                trace("decision", (step.path for step in steps))
        if steps[0].path == "needs_context":
            raise RoutingError("The referent is unresolved")
    if not lease.active:
        raise asyncio.CancelledError
    steps = append_pending_tail(steps, context, state.current_pending(lease), owner)
    # Capability settings may change while a clarification is pending.
    ensure_available(steps, paths)
    ready = await prepare(
        router,
        steps,
        context,
        extensions,
        pending_identity=identity,
        first_call=selected,
    )
    return ready, steps


async def recover_turn(
    router: IntentRouter,
    state: RoutingState,
    extensions: Mapping[str, LocalTool],
    text: str,
    paths: tuple[str, ...],
    lease: Lease,
    owner: str,
) -> tuple[list[Prepared], tuple[RouteStep, ...]] | None:
    """Try one grounded repair before dispatch and accept only a complete read-only plan."""
    if not can_recover(text) or not isinstance(router, TranscriptRecoveryRouter):
        return None
    context: RouteContext = state.context(owner)
    if summary := state.session_summary(lease, owner):
        context = (*context, {SUMMARY_FIELD: summary})
    if not lease.active:
        raise asyncio.CancelledError
    trace("recovery_started")
    try:
        async with asyncio.timeout(RECOVERY_TIMEOUT_SECONDS):
            candidate = await router.recover_transcript(text, paths, context)
            if not lease.active:
                raise asyncio.CancelledError
            if candidate is None:
                return None
            steps = validate_steps(candidate.text, candidate.steps, paths)
            steps = append_pending_tail(
                steps, context, state.current_pending(lease), owner
            )
            if any(
                step.path not in READ_ONLY_PATHS or step.path in extensions
                for step in steps
            ):
                return None
            ensure_available(steps, paths)
            ready = await prepare(router, steps, context, extensions)
            if not lease.active:
                raise asyncio.CancelledError
            if any(item.missing for item in ready):
                return None
    except Exception:
        # A failed repair leaves the original transcript available for the reply.
        if not lease.active:
            raise asyncio.CancelledError
        return None
    telemetry.log(
        "routing",
        "info",
        "routing_transcript_recovered",
        "Transcript repaired before routing.",
        telemetry.turn.get(),
    )
    trace("recovery_accepted", (step.path for step in steps))
    return ready, steps
