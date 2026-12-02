"""Route voice requests and execute validated steps, using only scoped, confirmed context."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import aclosing
from dataclasses import replace
from uuid import uuid4

from xupon.bootstrap.regional import message
from xupon.conversation.routing.catalogue import START_REGISTRATION, validate_call
from xupon.conversation.routing.contracts import (
    IntentRouter,
    RECENT_RECORD_LIMIT,
    RouterUnavailable,
    RouteStep,
    RoutingError,
)
from xupon.conversation.routing.execution import StreamItem, Writer, execute
from xupon.conversation.routing.planning import (
    ensure_available,
    plan_turn,
    recover_turn,
)
from xupon.conversation.routing.state import Pending, RoutingState
from xupon.conversation.routing.steps import (
    LocalTool as LocalTool,
    Prepared,
    RegistrationAlone,
    available,
    boolean_slot,
    context_owner,
    prepare,
    record_for,
    specifications,
)
from xupon.conversation.routing.summary import note_for
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.registration import NAME
from xupon.features.people.workflow import (
    NOTIFICATION_FUNCTION,
    PeopleTurn,
    SecretRequired,
)
from xupon.storage.routing_trace import trace


def spoken(key: str) -> str:
    """Resolve a routing message in the configured speech language."""
    return message("router." + key, spoken=True)


def speaker_key(speaker: dict[str, object] | None) -> str:
    """Derive the ownership key used to isolate speaker-specific pending requests."""
    known = (
        speaker.get("speaker_id")
        if speaker and speaker.get("phase") == "known"
        else None
    )
    return known if isinstance(known, str) and known.strip() else ""


def private_request(text: str, people: PeopleTurn | None) -> Prepared | None:
    """Resume locally verified operations without passing private interview data to the model."""
    # Only the onboarding challenge can create this sealed continuation. Its arguments
    # never go to the general router. The domain verifies ownership again on dispatch.
    if people is None or not people.authorized_call:
        return None
    request = people.authorized_call
    paths = {
        "calendario": "tools.calendar",
        NOTIFICATION_FUNCTION: "tools.notifications",
    }
    name = request["name"]
    if name not in paths:
        raise RoutingError("Unexpected private continuation")
    step = RouteStep(paths[name], text)
    call = ToolCall(name, request["args"])
    validate_call(call, specifications(step, {}))
    return Prepared(step, 0, call)


class RouteCoordinator:
    """Plan and validate a turn before dispatch and keep clarifications scoped to their owner."""

    def __init__(
        self,
        router: IntentRouter,
        *,
        extensions: Mapping[str, LocalTool] | None = None,
        context_limit: int = RECENT_RECORD_LIMIT,
    ) -> None:
        """Bind the dedicated router, installed extensions and bounded session history."""
        self.router = router
        self.state = RoutingState(context_limit)
        self.extensions = dict(extensions or {})

    def reset(self) -> None:
        """Invalidate pending work and erase compact route context when a session ends."""
        self.state.reset()

    async def aclose(self) -> None:
        """Close the intent adapter and retire pending routing state."""
        self.state.close()
        await self.router.aclose()

    async def stream(
        self,
        text: str,
        *,
        writer: Writer,
        services: ToolServices,
        conversation_id: str | None = None,
        turn_id: str | int | None = None,
        speaker: dict[str, object] | None = None,
        people: PeopleTurn | None = None,
        on_intent: Callable[[str], None] | None = None,
        clarify: bool = False,
    ) -> AsyncGenerator[StreamItem, None]:
        """Deliver ordered replies and tool progress under the lease for this turn."""
        lease, fresh = self.state.begin(conversation_id, turn_id)
        if not fresh:
            if lease.expired:
                yield spoken("stale_turn")
                return
            settled = not lease.uncertain and (
                lease.completed or lease.dispatched <= lease.acknowledged
            )
            yield spoken("already_handled" if settled else "uncertain")
            return
        owner = speaker_key(speaker)
        paths = available(services, people is not None, self.extensions)

        def intent(value: str) -> None:
            """Inform the playback owner of the chosen response mode."""
            if on_intent:
                on_intent(value)

        try:
            private: Prepared | None = None
            prepared: list[Prepared] = []
            steps: tuple[RouteStep, ...] = ()
            try:
                if not clarify:
                    private = private_request(text, people)
                if private:
                    if private.step.path not in paths:
                        raise RoutingError("Unavailable private continuation")
                    pending = self.state.take_pending(lease)
                    grant = people.authorized_call if people else None
                    suffix = (
                        pending.tail
                        if pending
                        and pending.challenge_key
                        and grant
                        and (grant.get("routing_continuation") == pending.challenge_key)
                        else ()
                    )
                    ensure_available(suffix, paths)
                    prepared, steps = [private], (private.step, *suffix)
                elif not clarify:
                    prepared, steps = await plan_turn(
                        self.router,
                        self.state,
                        self.extensions,
                        text,
                        paths,
                        lease,
                        owner,
                        people,
                    )
            except RouterUnavailable:
                trace("rejected")
                raise
            except RegistrationAlone:
                trace("clarification")
                intent("clarify")
                yield spoken("registration_alone")
                return
            except RoutingError:
                trace("rejected")
                prepared, steps = [], ()
            except Exception:
                trace("rejected")
                trace("clarification")
                intent("clarify")
                yield spoken("clarify")
                return
            if (
                private is None
                and (people is None or people.authorized_call is None)
                and (not prepared or prepared[0].step.path == "clarify")
            ):
                recovered = await recover_turn(
                    self.router, self.state, self.extensions, text, paths, lease, owner
                )
                if recovered is None:
                    step = RouteStep("conversation.answer", text)
                    prepared, steps = [Prepared(step, 0)], (step,)
                    trace("fallback", (step.path,))
                else:
                    prepared, steps = recovered
            if not lease.active:
                raise asyncio.CancelledError
            if not prepared:
                trace("clarification")
                intent("clarify")
                yield spoken("clarify")
                return
            if private is None:
                self.state.take_pending(lease)
            for item in prepared:
                if not lease.active:
                    raise asyncio.CancelledError
                step = item.step
                if item.index:
                    yield "\n\n"
                    if not lease.active:
                        raise asyncio.CancelledError
                if item.missing:
                    trace("clarification", (step.path,), tool=item.missing.tool_name)
                    intent("clarify")
                    tail = steps[item.index + 1 :]
                    pending_owner = context_owner(step.path, owner) or owner
                    if not owner and any(
                        context_owner(future.path, "") for future in tail
                    ):
                        tail = ()
                    slot = boolean_slot(item, self.extensions)
                    self.state.ask(
                        lease,
                        Pending(
                            record_for(item, "pending"),
                            pending_owner,
                            tail,
                            slot,
                            dict(item.missing.known_arguments) if slot else {},
                            search_options=item.missing.search_options,
                        ),
                    )
                    lease.completed = True
                    yield item.missing.question
                    return
                if step.path == "unavailable":
                    trace("dispatch", (step.path,))
                    intent("answer")
                    yield spoken("unavailable")
                    continue
                if step.path == "conversation.reset":
                    trace("dispatch", (step.path,))
                    new = self.state.rotate(lease)
                    yield {"event": "routed_reset", "session_id": new}
                    if not lease.active:
                        raise asyncio.CancelledError
                    if people:
                        people = await people.workflow.turn(new, speaker, step.text, ())
                    intent("answer")
                    yield spoken("reset")
                    continue
                if step.path == "conversation.answer":
                    trace("dispatch", (step.path,))
                    intent("answer")
                    async with aclosing(writer(step.text, None)) as output:
                        async for part in output:
                            if not lease.active:
                                raise asyncio.CancelledError
                            yield part
                    record = record_for(item, "completed")
                    # Unidentified conversation notes stay in this session's
                    # unidentified routing audience.
                    if not owner:
                        record.pop("subjects", None)
                    note = note_for(step)
                    self.state.record(
                        lease,
                        (owner or None) if note or "subjects" in record else "",
                        record,
                        topic=note,
                    )
                    continue
                if item.call is None or not self.state.dispatch(lease, item.index):
                    return
                trace("dispatch", (step.path,), tool=item.call.name)
                if item.call.name == START_REGISTRATION:
                    intent("answer")
                    lease.completed = True
                    yield {"event": "registration_started"}
                    yield NAME
                    return
                if people is not None and item is not private:
                    people.question = step.text
                execution = execute(
                    self.extensions.get(step.path),
                    self.state,
                    item,
                    lease,
                    owner,
                    services,
                    writer,
                    people,
                    intent,
                )
                try:
                    async with aclosing(execution):
                        async for tool_item in execution:
                            yield tool_item
                except SecretRequired as challenge:
                    trace("clarification", (step.path,), tool=item.call.name)
                    # The private interview returns this opaque token only with the sealed
                    # call. Another grant for the same person cannot release these steps.
                    key = uuid4().hex
                    challenge.call["routing_continuation"] = key
                    self.state.ask(
                        lease,
                        Pending(
                            {},
                            ":secret:",
                            steps[item.index + 1 :],
                            challenge_key=key,
                            prepared=tuple(prepared[item.index + 1 :]),
                        ),
                    )
                    raise
                if item.missing:
                    trace("clarification", (step.path,), tool=item.call.name)
                    # An existing domain workflow owns identity resolution and the sealed arguments.
                    identity = (
                        people.pending_identity_path(item.missing.question)
                        if people
                        else None
                    )
                    owner_key = context_owner(step.path, owner) or owner
                    if identity:
                        record = {
                            "path": identity,
                            "outcome": "pending",
                            "missing": "speaker identity",
                        }
                        owner_key = owner
                    else:
                        record = record_for(item, "pending")
                    self.state.ask(
                        lease,
                        Pending(
                            record,
                            owner_key,
                            steps[item.index + 1 :],
                            prepared=tuple(prepared[item.index + 1 :]),
                        ),
                    )
                    lease.completed = True
                    return
                if private is item and len(steps) > 1:
                    if not item.successful:
                        return
                    # Successful verification authorizes exactly one call. A later action
                    # goes through ordinary ownership checks, including a fresh challenge.
                    if people is not None:
                        people.verified_profile = None
                        people.authorized_call = None
                        people = await people.workflow.turn(
                            lease.session, speaker, "", ()
                        )
                    try:
                        cached = pending.prepared if pending else ()
                        later = cached or await prepare(
                            self.router, steps[1:], (), self.extensions
                        )
                    except RouterUnavailable:
                        trace("rejected")
                        raise
                    except RegistrationAlone:
                        trace("clarification")
                        yield spoken("registration_alone")
                        return
                    except RoutingError:
                        trace("rejected")
                        trace("clarification")
                        yield spoken("clarify")
                        return
                    prepared.extend(
                        replace(future, index=i + 1) for i, future in enumerate(later)
                    )
            lease.completed = True
        finally:
            lease.active = False
