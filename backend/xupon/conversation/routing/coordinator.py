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
    Clarification, IntentRouter, RouteContext, RouterUnavailable, RouteStep, RoutingError, validate_steps)
from xupon.conversation.routing.execution import StreamItem, Writer, execute
from xupon.conversation.routing.state import Lease, Pending, RoutingState
from xupon.conversation.routing.steps import (
    LocalTool as LocalTool, Prepared, RegistrationAlone, available, boolean_slot, context_owner, prepare, record_for,
    specifications)
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.registration import NAME
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleTurn, SecretRequired


def spoken(key: str) -> str:
    """Resolve a routing message in the configured speech language."""
    return message("router." + key, spoken=True)


def speaker_key(speaker: dict[str, object] | None) -> str:
    """Derive the ownership key used to isolate speaker-specific pending requests."""
    known = speaker.get("speaker_id") if speaker and speaker.get("phase") == "known" else None
    return known if isinstance(known, str) and known.strip() else ""


def private_request(text: str, people: PeopleTurn | None) -> Prepared | None:
    """Resume locally verified operations without passing private interview data to the model."""
    # Only the onboarding challenge can create this sealed continuation. Its arguments
    # never go to the general router. The domain verifies ownership again on dispatch.
    if people is None or not people.authorized_call:
        return None
    request = people.authorized_call
    paths = {"calendario": "tools.calendar", NOTIFICATION_FUNCTION: "tools.notifications"}
    name = request["name"]
    if name not in paths:
        raise RoutingError("Unexpected private continuation")
    step = RouteStep(paths[name], text)
    call = ToolCall(name, request["args"])
    validate_call(call, specifications(step, {}))
    return Prepared(step, 0, call)


def ensure_available(steps: tuple[RouteStep, ...], paths: tuple[str, ...]) -> None:
    """Reject any classification step outside the paths offered for this turn."""
    if any(step.path not in (*paths, "conversation.answer", "conversation.reset", "unavailable", "clarify") for step in steps):
        raise RoutingError("A pending branch is unavailable")


class RouteCoordinator:
    """Plan and validate a turn before dispatch and keep clarifications scoped to their owner."""
    def __init__(self, router: IntentRouter, *, extensions: Mapping[str, LocalTool] | None = None,
                 context_limit: int = 2) -> None:
        """Bind the dedicated router, installed extensions and bounded session history."""
        self.router = router
        self.state = RoutingState(context_limit)
        self.extensions = dict(extensions or {})

    def reset(self) -> None:
        """Invalidate pending work and erase compact route context when a session ends."""
        self.state.reset()

    async def aclose(self) -> None:
        """Close the intent adapter and retire pending routing state."""
        self.reset()
        await self.router.aclose()

    async def _plan(self, text: str, paths: tuple[str, ...], lease: Lease, owner: str, people: PeopleTurn | None
                    ) -> tuple[list[Prepared], tuple[RouteStep, ...]]:
        """Resolve pending slots and classify new intents using only eligible compact context."""
        context: RouteContext = ()
        steps = validate_steps(text, await self.router.classify(text, paths), paths)
        if not lease.active:
            raise asyncio.CancelledError
        identity = people.pending_identity_path() if people else None
        short_reply = text.casefold().strip(" \t.!?,") in {"yes", "no", "sim", "não", "nao"}
        pending = self.state.current_pending(lease)
        if pending and pending.owner and pending.owner != owner:
            identity = None
            pending = None
        if identity and people and len(steps) == 1 and steps[0].path in (identity, "needs_context"):
            continuation = people.pending_identity_call()
            if continuation:
                step = RouteStep(identity, text)
                validate_call(continuation, specifications(step, {}))
                rest = pending.tail if pending and pending.record["path"] == identity else ()
                ensure_available(rest, paths)
                if not rest:
                    self.state.take_pending(lease)
                    return [Prepared(step, 0, continuation)], (step,)
                cached = pending.prepared if pending else ()
                plan = cached or await prepare(self.router, rest, (), self.extensions)
                ready = [replace(item, index=i + 1) for i, item in enumerate(plan)]
                self.state.take_pending(lease)
                return [Prepared(step, 0, continuation), *ready], (step, *rest)
        if short_reply:
            # Receipt questions originate in the notification workflow. Ownership and
            # the scheduled receipt are checked again by that feature on execution.
            if (people and self.state.current_pending(lease) is None and len(steps) == 1
                    and steps[0].path in ("tools.notifications", "needs_context")
                    and people.requested_notification_action() == "confirmar_recebimento"):
                step = RouteStep("tools.notifications", text)
                return [Prepared(step, 0, ToolCall(NOTIFICATION_FUNCTION, {"acao": "confirmar_recebimento"}))], (step,)
            if (not pending or not pending.boolean_slot or len(steps) != 1
                    or steps[0].path not in (pending.record["path"], "needs_context")):
                raise RoutingError("A bare reply requires an outstanding boolean question")
            step = RouteStep(str(pending.record["path"]), text)
            ensure_available((step, *pending.tail), paths)
            args = dict(pending.known_arguments)
            args[pending.boolean_slot] = text.casefold().strip(" \t.!?,") in ("yes", "sim")
            call = ToolCall(str(pending.record["tool"]), args)
            validate_call(call, specifications(step, self.extensions))
            ready = await prepare(self.router, pending.tail, (), self.extensions)
            for item in ready:
                item.index += 1
            self.state.take_pending(lease)
            return [Prepared(step, 0, call), *ready], (step, *pending.tail)
        if steps[0].path == "needs_context":
            context = self.state.context(owner)
            if identity and self.state.limit:
                records: list[Mapping[str, object]] = list(context)
                records.append({"path": identity, "outcome": "pending", "missing": "speaker name"})
                context = records[-self.state.limit:]
            if context:
                steps = validate_steps(text, await self.router.classify(text, paths, context), paths)
            if steps[0].path == "needs_context":
                raise RoutingError("The referent is unresolved")
        if not lease.active:
            raise asyncio.CancelledError
        pending = self.state.current_pending(lease)
        if (context and pending and steps[0].resumes_pending and (not pending.owner or pending.owner == owner)
                and (steps[0].path == pending.record["path"] or pending.record["path"] == "clarify") and len(steps) == 1):
            # Earlier successful steps are deliberately absent. Only unstarted work
            # following the pending question may follow its answer.
            steps = (*steps, *pending.tail)
        # Capability settings may change while a clarification is pending.
        ensure_available(steps, paths)
        ready = await prepare(self.router, steps, context, self.extensions, pending_identity=identity)
        self.state.take_pending(lease)
        return ready, steps

    async def stream(self, text: str, *, writer: Writer, services: ToolServices,
                     conversation_id: str | None = None, turn_id: str | int | None = None,
                     speaker: dict[str, object] | None = None, people: PeopleTurn | None = None,
                     on_intent: Callable[[str], None] | None = None,
                     clarify: bool = False) -> AsyncGenerator[StreamItem, None]:
        """Deliver ordered replies and tool progress under the lease for this turn."""
        lease, fresh = self.state.begin(conversation_id, turn_id)
        if not fresh:
            settled = not lease.uncertain and (lease.completed or lease.dispatched <= lease.acknowledged)
            yield spoken("already_handled" if settled else "uncertain")
            return
        owner = speaker_key(speaker)
        paths = available(services, people is not None, self.extensions)

        def intent(value: str) -> None:
            """Inform the playback owner of the chosen response mode."""
            if on_intent:
                on_intent(value)

        try:
            if clarify:
                intent("clarify")
                yield spoken("clarify")
                return
            try:
                steps: tuple[RouteStep, ...]
                private = private_request(text, people)
                if private:
                    if private.step.path not in paths:
                        raise RoutingError("Unavailable private continuation")
                    pending = self.state.take_pending(lease)
                    grant = people.authorized_call if people else None
                    suffix = pending.tail if pending and pending.challenge_key and grant and (
                        grant.get("routing_continuation") == pending.challenge_key) else ()
                    ensure_available(suffix, paths)
                    prepared, steps = [private], (private.step, *suffix)
                else:
                    prepared, steps = await self._plan(text, paths, lease, owner, people)
            except RouterUnavailable:
                raise
            except RegistrationAlone:
                intent("clarify")
                yield spoken("registration_alone")
                return
            except Exception:
                intent("clarify")
                yield spoken("clarify")
                return
            for item in prepared:
                if not lease.active:
                    raise asyncio.CancelledError
                step = item.step
                if item.index:
                    yield "\n\n"
                    if not lease.active:
                        raise asyncio.CancelledError
                if item.missing:
                    intent("clarify")
                    tail = steps[item.index + 1:]
                    pending_owner = context_owner(step.path, owner) or owner
                    if not owner and any(context_owner(future.path, "") for future in tail):
                        tail = ()
                    slot = boolean_slot(item, self.extensions)
                    self.state.ask(lease, Pending(record_for(item, "pending"), pending_owner, tail,
                                                  slot, dict(item.missing.known_arguments) if slot else {}))
                    lease.completed = True
                    yield item.missing.question
                    return
                if step.path == "unavailable":
                    intent("answer")
                    yield spoken("unavailable")
                    continue
                if step.path == "conversation.reset":
                    new = self.state.rotate(lease)
                    yield {"event": "routed_reset", "session_id": new}
                    if not lease.active:
                        raise asyncio.CancelledError
                    if people:
                        people = await people.workflow.turn(new, speaker, step.text, ())
                    clear_research = getattr(services.research, "reset_conversation", None)
                    if callable(clear_research):
                        try:
                            await clear_research(new)
                        except Exception:
                            yield {"event": "notice", "message": spoken("research_reset"), "error": True}
                    intent("answer")
                    yield spoken("reset")
                    continue
                if step.path == "conversation.answer":
                    intent("answer")
                    async with aclosing(writer(step.text, None)) as output:
                        async for part in output:
                            if not lease.active:
                                raise asyncio.CancelledError
                            yield part
                    record = record_for(item, "completed")
                    # A direct reply can mention a person or another private subject. Only
                    # a verified speaker may reuse the model's free-form subject labels.
                    if not owner:
                        record.pop("subjects", None)
                    self.state.record(lease, owner if "subjects" in record else "", record)
                    continue
                if item.call is None or not self.state.dispatch(lease, item.index):
                    return
                if item.call.name == START_REGISTRATION:
                    intent("answer")
                    lease.completed = True
                    yield {"event": "registration_started"}
                    yield NAME
                    return
                if people is not None and item is not private:
                    people.question = step.text
                execution = execute(self.extensions.get(step.path), self.state, item, lease, owner, services, writer, people, intent)
                try:
                    async with aclosing(execution):
                        async for tool_item in execution:
                            yield tool_item
                except SecretRequired as challenge:
                    # The private interview returns this opaque token only with the sealed
                    # call. Another grant for the same person cannot release these steps.
                    key = uuid4().hex
                    challenge.call["routing_continuation"] = key
                    self.state.ask(lease, Pending({}, ":secret:", steps[item.index + 1:], challenge_key=key,
                                                  prepared=tuple(prepared[item.index + 1:])))
                    raise
                if item.missing:
                    # An existing domain workflow owns identity resolution and the sealed arguments.
                    identity = people.pending_identity_path(item.missing.question) if people else None
                    owner_key = context_owner(step.path, owner) or owner
                    if identity:
                        record = {"path": identity, "outcome": "pending", "missing": "speaker identity"}
                        owner_key = owner
                    else:
                        record = record_for(item, "pending")
                    self.state.ask(lease, Pending(record, owner_key, steps[item.index + 1:],
                                                  prepared=tuple(prepared[item.index + 1:])))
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
                        people = await people.workflow.turn(lease.session, speaker, "", ())
                    try:
                        cached = pending.prepared if pending else ()
                        later = cached or await prepare(self.router, steps[1:], (), self.extensions)
                    except RouterUnavailable:
                        raise
                    except RegistrationAlone:
                        yield spoken("registration_alone")
                        return
                    except RoutingError:
                        yield spoken("clarify")
                        return
                    prepared.extend(replace(future, index=i + 1) for i, future in enumerate(later))
            lease.completed = True
        finally:
            lease.active = False
