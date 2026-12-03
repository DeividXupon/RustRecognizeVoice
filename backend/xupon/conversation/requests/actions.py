"""Validate and execute one policy strategy under the current turn lease."""

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import asdict, dataclass
from typing import cast

from xupon.conversation.requests.checkpoints import Checkpoints
from xupon.conversation.requests.contracts import (
    Action,
    JsonObject,
    PolicyError,
    RequestError,
    object_value,
)
from xupon.conversation.requests.effect_grounding import (
    effect_scope,
    validate_effect,
    web_lookup_denied,
)
from xupon.conversation.requests.execution import (
    PreparedTool,
    ToolOutcome,
    execute_tool,
    prepare_tool,
)
from xupon.conversation.routing.contracts import ToolSpec
from xupon.conversation.routing.state import Lease
from xupon.conversation.routing.steps import LocalTool
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.workflow import AUTHOR_FUNCTION, PeopleTurn, SecretRequired


@dataclass(frozen=True, slots=True)
class ApprovedAction:
    """Hold the validated tool and the exact current phrase that grounded it."""

    tool: PreparedTool
    source_quote: str
    source_key: str = ""


def grounded_action(
    action: Action,
    specs: Sequence[ToolSpec],
    messages: Sequence[str],
    resolved: str,
    *,
    action_intended: bool,
    locally_authorized: bool = False,
) -> ApprovedAction:
    """Reject proposed effects absent a direct user request and grounded source phrase."""
    tool = str(action.action["tool"])
    quote = str(action.action["source_quote"])
    source = next((line for line in reversed(messages) if quote in line), "")
    if not source or not quote.strip():
        raise PolicyError("Tool proposal does not quote the user")
    if tool == "consultar_web" and (
        web_lookup_denied(source, quote)
        or source != messages[-1]
        and web_lookup_denied(messages[-1], "")
    ):
        raise RequestError("The user declined web research")
    prepared = prepare_tool(
        ToolCall(tool, object_value(action.action["arguments"])),
        specs,
        original=source,
        resolved=resolved,
    )
    if prepared.effect != "read" and not locally_authorized:
        if not action_intended:
            raise RequestError("A state change requires a direct user request")
        try:
            validate_effect(prepared.call, source, quote, resolved, messages[-1])
        except RequestError as error:
            if len(messages) > 1 and source == messages[-1]:
                raise PolicyError(
                    "For a resumed action, quote the exact authorization in the initial request "
                    "and use the latest message to fill its missing detail"
                ) from error
            raise
    scope = effect_scope(source, quote) if prepared.effect != "read" else ""
    return ApprovedAction(prepared, quote, scope)


def active(lease: Lease) -> None:
    """Reject progress and publication after the owning turn is superseded."""
    if not lease.active:
        raise asyncio.CancelledError


class ActionRunner:
    """Execute schema-checked actions once and record observed results progressively."""

    def __init__(
        self,
        checkpoints: Checkpoints,
        lease: Lease,
        services: ToolServices,
        people: PeopleTurn | None,
        extensions: Mapping[str, LocalTool],
        on_intent: Callable[[str], None],
    ) -> None:
        """Bind execution ports to the current turn and distinct request ID."""
        self.checkpoints, self.lease, self.services = checkpoints, lease, services
        self.people, self.extensions, self.on_intent = people, extensions, on_intent
        self.local_claims: set[str] = set()
        self.dispatched = 0

    def discard_private_grant(self) -> None:
        """Restore the independent speaker identity after executing one sealed operation."""
        if self.people is None or self.people.authorized_call is None:
            return
        self.people.authorized_call = None
        self.people.verified_profile = None
        self.people.actor = None
        self.people.refresh_actor()
        self.people.question = self.people.previous = self.people.settings_person = ""

    async def _record_result(
        self,
        selected: ApprovedAction,
        outcome: ToolOutcome,
        retry: int | None = None,
    ) -> ToolOutcome:
        """Record the tool's result in its current strategy. A skipped dispatch has no retry number."""
        active(self.lease)
        request = self.checkpoints.request
        prepared = selected.tool
        await self.checkpoints.journal.record(
            request.request_id,
            "tool_result",
            status=request.status,
            iteration=request.replan_count + 1,
            tool=prepared.call.name,
            retry_count=retry,
            outcome=outcome.status,
            payload={
                "tool": prepared.call.name,
                "effect": prepared.effect,
                "arguments": prepared.call.arguments,
                "operation_key": prepared.operation_key,
                "source_key": selected.source_key,
                "result": asdict(outcome),
            },
        )
        active(self.lease)
        return outcome

    async def run(
        self, selected: ApprovedAction
    ) -> AsyncGenerator[JsonObject | ToolOutcome, None]:
        """Reserve effects, honor cancellation, and limit technical retries to safe reads."""
        prepared = selected.tool
        call = prepared.call
        request = self.checkpoints.request
        journal = self.checkpoints.journal
        request_id = request.request_id
        effect_key = selected.source_key or prepared.operation_key
        mutating = prepared.effect in {"mutation", "destructive", "control"}
        active(self.lease)
        matching_results = (
            result
            for attempt in request.attempts()
            for result in cast(list[JsonObject], attempt["results"])
            if result.get("operation_key") == prepared.operation_key
        )
        if mutating:
            duplicate = next(
                (
                    result
                    for result in matching_results
                    if result.get("status") in {"success", "partial", "uncertain"}
                ),
                None,
            )
            if duplicate:
                yield await self._record_result(
                    selected,
                    ToolOutcome(
                        "failed" if duplicate["status"] == "success" else "uncertain",
                        error_code="duplicate_effect",
                    ),
                )
                return
            if effect_key in self.local_claims or not await journal.claim(
                request_id,
                effect_key,
                iteration=request.replan_count + 1,
                tool=call.name,
                arguments=call.arguments,
            ):
                previous = await journal.effect_outcome(request_id, effect_key)
                yield await self._record_result(
                    selected,
                    ToolOutcome(
                        "uncertain" if previous != "committed" else "failed",
                        error_code="duplicate_effect",
                    ),
                )
                return
            self.local_claims.add(effect_key)
            if not self.lease.active:
                await journal.finish_effect(request_id, effect_key, outcome="released")
                self.local_claims.discard(effect_key)
                raise asyncio.CancelledError
        elif next(matching_results, None) is not None:
            yield await self._record_result(
                selected, ToolOutcome("failed", error_code="repeated_strategy")
            )
            return
        self.dispatched += 1
        index = self.dispatched
        if mutating:
            self.lease.dispatched.add(index)
        try:
            outcome = ToolOutcome("failed", error_code="missing_tool_outcome")
            for retry in range(1 if mutating else 2):
                active(self.lease)
                if self.people is not None and not self.people.authorized_call:
                    self.people.question = selected.source_quote
                stream = execute_tool(
                    self.services,
                    prepared,
                    conversation_id=self.lease.session,
                    people=self.people,
                    extension=self.extensions.get(call.name),
                    active=lambda: self.lease.active,
                    on_intent=self.on_intent,
                    step_index=index,
                    on_calendar_commit=(
                        lambda conn, _result: journal.commit_effect(
                            conn, request_id, effect_key
                        )
                    )
                    if mutating and call.name in {"calendario", AUTHOR_FUNCTION}
                    else None,
                )
                async with aclosing(stream):
                    async for item in stream:
                        if isinstance(item, ToolOutcome):
                            outcome = item
                        else:
                            yield item
                await self._record_result(selected, outcome, retry)
                if outcome.status != "failed" or not outcome.retryable:
                    break
            if mutating:
                final = {
                    "success": "committed",
                    "clarify": "released",
                    "uncertain": "uncertain",
                    "partial": "uncertain",
                }.get(outcome.status, "failed")
                await journal.finish_effect(request_id, effect_key, outcome=final)
                if final == "uncertain":
                    self.lease.uncertain = True
                else:
                    self.lease.acknowledged.add(index)
                if final == "released":
                    self.local_claims.discard(effect_key)
            active(self.lease)
            yield outcome
        except SecretRequired:
            if mutating:
                await journal.finish_effect(request_id, effect_key, outcome="released")
                self.lease.acknowledged.add(index)
            raise
        except BaseException:
            if mutating:
                self.lease.uncertain = True
                await journal.finish_effect(request_id, effect_key, outcome="uncertain")
            raise
