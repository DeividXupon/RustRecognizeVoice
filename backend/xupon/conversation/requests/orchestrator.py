"""Own the lifecycle of an interpreted request across both voice pipelines."""

import asyncio
import sqlite3
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import aclosing
from uuid import uuid4

from xupon.conversation.ports import (
    AnswerError,
    HistoryItem,
    InputSource,
    KEYBOARD_SCOPE,
)
from xupon.conversation.requests.actions import ActionRunner, active
from xupon.conversation.requests.checkpoints import Checkpoints, restore
from xupon.conversation.requests.contracts import (
    ContextResolution,
    Input,
    JsonObject,
    RequestContext,
)
from xupon.conversation.requests.continuation import (
    PrivateContinuations,
    cancel_pending,
    cancels_pending,
    local_request,
    notification_receipt,
    restore_steps,
)
from xupon.conversation.requests.diagnostics import failure_notice
from xupon.conversation.requests.execution import available_tools
from xupon.conversation.requests.loop import AgentLoop, localized
from xupon.conversation.requests.reset import split_reset
from xupon.conversation.requests.semantics import (
    Semantics,
    history_pairs,
    writer_messages,
)
from xupon.conversation.routing.contracts import StructuredModel, TopicNote
from xupon.conversation.routing.coordinator import speaker_key, spoken
from xupon.conversation.routing.execution import StreamItem, Writer
from xupon.conversation.routing.state import Lease, RoutingState
from xupon.conversation.routing.steps import LocalTool
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.workflow import PeopleTurn, SecretRequired
from xupon.storage.requests import RequestJournal

_YES = frozenset({"yes", "yes please", "sim", "confirmo", "pode executar", "i confirm"})


def _choice(text: str) -> str:
    """Normalize case and punctuation around an explicit short control response."""
    return " ".join(text.casefold().strip(" .!?,\t\n").split())


class RequestOrchestrator:
    """Connect intent and policy inference to a bounded execution and evaluation loop."""

    def __init__(
        self,
        model: StructuredModel,
        *,
        max_replans: int = 3,
        journal: RequestJournal | None = None,
        extensions: Mapping[str, LocalTool] | None = None,
    ) -> None:
        """Pin the deployment's validated budget and reuse the existing turn fence."""
        if type(max_replans) is not int or not 0 <= max_replans <= 3:
            raise ValueError("max_replans must be an integer from zero to three")
        self.model, self.max_replans = model, max_replans
        self.journal = journal if journal is not None else RequestJournal()
        self.semantics = Semantics(model, self.journal.protect)
        self.extensions = {
            extension.spec.name: extension for extension in (extensions or {}).values()
        }
        self.state = RoutingState(4)
        self._private: PrivateContinuations = {}
        self._owners: dict[str, str] = {}

    def reset(self) -> None:
        """Invalidate active turns and locally held private authorizations on session expiry."""
        self.state.reset()
        self._private.clear()
        self._owners.clear()

    async def aclose(self) -> None:
        """Release the shared provider without allowing late publications."""
        self.reset()
        self.state.close()
        await self.model.aclose()

    async def _new(self, item: Input, lease: Lease, owner: str) -> RequestContext:
        """Admit a durable request before calling semantic components."""
        request = RequestContext(uuid4().hex, [item], self.max_replans)
        await self.journal.create(
            request.request_id,
            session_id=lease.session,
            owner=owner,
            original_message=item.message,
            max_replans=request.max_replans,
            turn_key=lease.turn,
            source=item.source,
        )
        self._owners[lease.turn] = owner
        return request

    async def _understand(
        self,
        checkpoints: Checkpoints,
        resolution: ContextResolution,
        pairs: Sequence[JsonObject],
        summary: str,
        pending: JsonObject | None,
    ) -> None:
        """Checkpoint the grounding and understanding before any policy proposal."""
        await checkpoints.transition("understanding")
        checkpoints.request.history = [
            row for row in pairs if row["id"] in resolution.history_ids
        ]
        intent = await self.semantics.understand(resolution, pairs, summary, pending)
        checkpoints.request.intents.append(intent)
        await checkpoints.record("structured_intent", intent.json())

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
        original_message: str | None = None,
        history: Sequence[HistoryItem] = (),
        on_writer_history: Callable[[Sequence[HistoryItem]], None] | None = None,
        source: InputSource = "stt",
    ) -> AsyncGenerator[StreamItem, None]:
        """Return progress, a focused question or one evaluated reply."""
        previous_session = self.state.session
        lease, fresh = self.state.begin(conversation_id, turn_id)
        if not fresh:
            yield spoken(
                "stale_turn"
                if lease.expired
                else "uncertain"
                if lease.uncertain
                else "already_handled"
            )
            return
        if previous_session != lease.session:
            self._owners.clear()
            self._private.clear()
        speaker_owner = speaker_key(speaker) if source == "stt" else ""
        if speaker_owner == KEYBOARD_SCOPE:
            speaker_owner = ""
        owner = KEYBOARD_SCOPE if source == "text" else speaker_owner
        notify = on_intent or (lambda _intent: None)
        checkpoints: Checkpoints | None = None
        loop: AgentLoop | None = None
        try:
            grant = people.authorized_call if people else None
            value = (
                localized("identity")
                if grant
                else original_message
                if original_message is not None
                else text
            )
            protected_input = await self.journal.protect(
                {
                    "original_message": value,
                    "normalized_message": text if not grant else value,
                },
            )
            if protected_input.get("truncated") is True:
                raise AnswerError(localized("failed"))
            item = Input(
                str(protected_input["original_message"]),
                str(protected_input["normalized_message"]),
                source,
            )
            reset_suffix = None if grant else split_reset(item.normalized)
            if reset_suffix is not None:
                item = Input(item.message, reset_suffix, source)
                reset_request = await self._new(item, lease, owner)
                checkpoints = Checkpoints(self.journal, reset_request)
                await checkpoints.transition("executing")
                retired = lease.session
                next_session = self.state.rotate(lease)
                self._private.clear()
                self._owners = {lease.turn: owner}
                await self.journal.rotate_request(
                    reset_request.request_id,
                    retired,
                    next_session,
                    turn_key=lease.turn,
                )
                await checkpoints.record("context_reset", {"status": "completed"})
                active(lease)
                yield {"event": "routed_reset", "session_id": next_session}
                history = ()
                if not reset_suffix:
                    await checkpoints.transition("evaluating")
                    await checkpoints.finish(
                        "completed", {"type": "reset", "message": spoken("reset")}
                    )
                    notify("answer")
                    lease.completed = True
                    yield spoken("reset")
                    return
                if people is not None:
                    people = await people.workflow.turn(
                        next_session, speaker, reset_suffix, ()
                    )
            pending = await self.journal.load_pending(lease.session, owner)
            choice = _choice(text)
            if not grant and cancels_pending(choice, pending):
                notify("answer")
                if pending:
                    reply = await cancel_pending(self.journal, pending, item, lease)
                else:
                    reply = localized("no_pending")
                    checkpoints = Checkpoints(
                        self.journal, await self._new(item, lease, owner)
                    )
                    await checkpoints.transition("executing")
                    await checkpoints.transition("evaluating")
                    await checkpoints.finish(
                        "completed", {"type": "response", "message": reply}
                    )
                lease.completed = True
                active(lease)
                yield reply
                return
            eligible = await self.journal.history_owners(lease.session)
            pairs = history_pairs(history, {**eligible, **self._owners}, owner)
            summary = self.state.session_summary(lease, owner)
            private_call = (
                ToolCall(grant["name"], grant["args"], grant.get("id"))
                if grant
                else people.pending_identity_call()
                or (notification_receipt(people) if pending is None else None)
                if people
                else None
            )
            waiting = (
                None
                if pending is None
                or pending.payload.get("kind") in {"private", "identity"}
                else pending.payload
            )
            # Send only the question and objective from an eligible pending request.
            hint = (
                {key: waiting.get(key) for key in ("kind", "question", "intent")}
                if waiting
                else None
            )
            confirm = bool(
                waiting
                and waiting.get("kind") == "confirm"
                and speaker_owner
                and choice in _YES
            )
            if not (private_call or confirm):
                if checkpoints is None:
                    request = await self._new(item, lease, owner)
                    checkpoints = Checkpoints(self.journal, request)
                else:
                    request = checkpoints.request
                await checkpoints.transition("contextualizing")
                resolution = await self.semantics.resolve(
                    item,
                    pairs,
                    summary,
                    hint,
                    uncertain=clarify,
                )
                active(lease)
                await checkpoints.record("resolved_context", resolution.json())
                if pending and resolution.resumes_pending:
                    resumed = restore(pending, item)
                    await self.journal.adopt(resumed.request_id, request.request_id)
                    resumed.transition("contextualizing")
                    request = resumed
                    checkpoints = Checkpoints(self.journal, request)
                request.resolutions.append(resolution)
                await self._understand(checkpoints, resolution, pairs, summary, hint)
                if on_writer_history is not None:
                    selected_history = [
                        row
                        for row in history
                        if row.get("turn_id") in resolution.history_ids
                    ]
                    protected_history = await self.journal.protect(
                        {"messages": selected_history}
                    )
                    on_writer_history(
                        writer_messages(protected_history.get("messages"))
                    )
                initial = None
            else:
                request, initial = await local_request(
                    item,
                    lease,
                    private_call,
                    grant,
                    pending
                    if confirm
                    or (
                        private_call
                        and not grant
                        and pending
                        and pending.payload.get("kind") == "identity"
                    )
                    else None,
                    private=self._private,
                    journal=self.journal,
                    create=lambda: self._new(item, lease, owner),
                )
                self._owners[lease.turn] = owner
                checkpoints = Checkpoints(self.journal, request)
                await checkpoints.transition("executing")
            tools = available_tools(
                services,
                people is not None,
                [extension.spec for extension in self.extensions.values()],
                pending_identity=bool(
                    people
                    and (private_call is not None or people.pending_identity_path()),
                ),
            )
            runner = ActionRunner(
                checkpoints, lease, services, people, self.extensions, notify
            )
            loop = AgentLoop(self.semantics, checkpoints, runner, tools, writer, notify)
            if pending and request.request_id == pending.request_id and initial is None:
                loop.resume_suffix = restore_steps(pending.payload.get("remaining"))
            if confirm and initial:
                selected = loop.planner.prepare(initial.steps[0])
                loop.confirmed = selected.tool.operation_key
            async with aclosing(loop.stream(initial)) as output:
                async for event in output:
                    active(lease)
                    yield event
            if (
                lease.completed
                and checkpoints.request.status in {"completed", "partially_completed"}
                and request.resolutions
            ):
                self._remember_topic(lease, owner, request)
        except SecretRequired as challenge:
            if checkpoints is not None and loop is not None:
                token = uuid4().hex
                challenge.call["routing_continuation"] = token
                self._private[token] = (
                    lease.session,
                    checkpoints.request,
                    restore_steps(loop.private_suffix),
                )
            raise
        except (asyncio.CancelledError, GeneratorExit):
            if checkpoints is not None and checkpoints.request.status not in {
                "completed",
                "partially_completed",
                "failed",
                "cancelled",
                "awaiting_user",
            }:
                await checkpoints.finish("cancelled", {"type": "cancelled"})
            raise
        except (AnswerError, sqlite3.Error, OSError, ValueError) as error:
            active(lease)
            notify("answer")
            reply = localized("failed")
            if checkpoints is not None:
                failure: JsonObject = {"code": type(error).__name__}
                if isinstance(error, sqlite3.Error) and hasattr(
                    error, "sqlite_errorname"
                ):
                    failure["sqlite_code"] = error.sqlite_errorname
                await checkpoints.record("stage_failure", failure)
                if loop is not None and (loop.had_progress or loop.receipts):
                    if checkpoints.request.status != "evaluating":
                        await checkpoints.transition("evaluating")
                    reply = await loop.partial()
                else:
                    await checkpoints.finish(
                        "failed", {"type": "response", "message": reply}
                    )
            active(lease)
            yield failure_notice(error)
            yield reply
        finally:
            lease.active = False

    def _remember_topic(
        self, lease: Lease, owner: str, request: RequestContext
    ) -> None:
        """Add a grounded public topic to the existing scoped session summary."""
        topic = request.resolutions[-1].current_topic
        note = request.intents[-1].topic_note
        if note and request.intents[-1].intent in {
            "information_retrieval",
            "conversation",
            "explanation",
        }:
            self.state.record(
                lease,
                owner or None,
                {},
                topic=TopicNote(str(note["subject"]), str(note["detail"])),
            )
            return
        if topic:
            self.state.record(lease, owner or None, {}, topic=TopicNote(topic, ""))
