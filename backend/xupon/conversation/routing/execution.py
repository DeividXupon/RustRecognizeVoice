"""Run a prevalidated call once, tracking confirmed results separately from receipt of the request."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from typing import TypeAlias

from xupon.bootstrap.regional import message
from xupon.conversation.routing.contracts import Clarification, RoutingError
from xupon.conversation.routing.state import Lease, RoutingState
from xupon.conversation.routing.steps import (
    LocalTool,
    Prepared,
    context_owner,
    record_for,
)
from xupon.conversation.routing.summary import note_for
from xupon.conversation.tool_dispatch import execute_call
from xupon.conversation.tools import ToolCall, ToolServices
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleTurn
from xupon.storage.telemetry import in_step

StreamItem: TypeAlias = str | dict[str, object]
Writer: TypeAlias = Callable[[str, dict[str, object] | None], AsyncGenerator[str, None]]


async def execute(
    extension: LocalTool | None,
    state: RoutingState,
    item: Prepared,
    lease: Lease,
    owner: str,
    services: ToolServices,
    writer: Writer,
    people: PeopleTurn | None,
    intent: Callable[[str], None],
) -> AsyncGenerator[StreamItem, None]:
    """Dispatch a prepared step once and record its outcome only while its lease owns the turn."""
    call = item.call
    if call is None:
        raise RoutingError("Expected a selected tool")
    confirmed = False
    failed = False
    pending = False

    def notify(value: str) -> None:
        """Forward the selected intent to the caller before producing its response."""
        nonlocal pending
        pending |= value == "clarify"
        intent(value)

    def acknowledge(result: dict[str, object] | None = None) -> None:
        """Record completion under the correct owner after successful execution."""
        nonlocal confirmed
        if not confirmed and not failed and not pending:
            state.record(
                lease,
                context_owner(item.step.path, owner),
                record_for(item, "completed", result),
                topic=note_for(item.step)
                if item.step.path in ("research.web", "tools.weather")
                else None,
            )
            lease.acknowledged.add(item.index)
            confirmed = True

    async def render(
        selected: ToolCall, result: dict[str, object]
    ) -> AsyncGenerator[str, None]:
        """Generate final wording using only the verified tool result as evidence."""
        acknowledge(result)
        async with aclosing(
            writer(item.step.text, {"tool": selected.name, "result": result})
        ) as output:
            async for token in output:
                if not lease.active:
                    raise asyncio.CancelledError
                yield token

    if extension:
        intent("tool")
        try:
            result = await extension.execute(call.arguments)
        except Exception:
            lease.uncertain = True
            yield message("router.uncertain", spoken=True)
            return
        if not lease.active:
            raise asyncio.CancelledError
        async with aclosing(render(call, result)) as output:
            async for token in output:
                if not lease.active:
                    raise asyncio.CancelledError
                yield token
        return
    execution = execute_call(
        services,
        call,
        render,
        conversation_id=lease.session,
        on_intent=notify,
        people=people,
        routed=True,
        search_query=item.search,
    )
    async with aclosing(execution):
        while True:
            if not lease.active:
                raise asyncio.CancelledError
            try:
                with in_step(item.index):
                    part = await anext(execution)
            except StopAsyncIteration:
                break
            if not lease.active:
                raise asyncio.CancelledError
            if isinstance(part, dict):
                if part.get("phase") == "error":
                    failed = True
                elif part.get("phase") == "done":
                    data = part.get("data")
                    if part.get("event") == "calendar" and isinstance(data, dict):
                        item.successful = (
                            data.get("status")
                            in {
                                "created",
                                "batch_created",
                                "existing",
                                "deleted",
                                "deleted_many",
                                "empty_scope",
                                "view",
                            }
                            or data.get("created") is True
                        )
                    acknowledge(data if isinstance(data, dict) else None)
            elif pending:
                item.missing = Clarification(part)
            yield part
    if (
        call.name == NOTIFICATION_FUNCTION
        and people is not None
        and not pending
        and not failed
    ):
        item.successful = people.notification_completed(call.arguments.get("acao"))
    acknowledge()
