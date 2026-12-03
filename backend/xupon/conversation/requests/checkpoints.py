"""Persist request state transitions and restore safe continuations."""

import time
from dataclasses import asdict
from typing import cast

from xupon.conversation.requests.contracts import (
    Input,
    JsonObject,
    RequestContext,
    RequestError,
    Status,
    object_value,
)
from xupon.conversation.requests.schemas import parse_intent
from xupon.storage.requests import PendingRequest, RequestJournal


class Checkpoints:
    """Record workflow boundaries under a single logical request ID."""

    def __init__(self, journal: RequestJournal, request: RequestContext) -> None:
        """Bind the durable journal and the current state holder."""
        self.journal = journal
        self.request = request
        self.started = time.monotonic()

    async def transition(self, status: Status) -> None:
        """Make each state observable before starting its corresponding operation."""
        self.request.transition(status)
        self.started = time.monotonic()
        execution = (
            {
                "replan_count": self.request.replan_count,
                "max_replans": self.request.max_replans,
            }
            if status in {"executing", "replanning"}
            else None
        )
        await self.journal.record(
            self.request.request_id,
            status,
            status=status,
            iteration=self.request.replan_count + 1,
            replan_count=self.request.replan_count,
            payload=execution,
        )

    async def record(
        self,
        stage: str,
        payload: JsonObject,
        *,
        tool: str | None = None,
        started: float | None = None,
    ) -> None:
        """Persist a result before exercising its effect on a subsequent stage."""
        await self.journal.record(
            self.request.request_id,
            stage,
            status=self.request.status,
            iteration=self.request.replan_count + 1,
            payload=payload,
            tool=tool,
            duration_ms=(
                time.monotonic() - (self.started if started is None else started)
            )
            * 1000,
        )

    async def suspend(
        self,
        kind: str,
        question: str,
        *,
        action: JsonObject | None,
        remaining: list[JsonObject],
    ) -> None:
        """Commit a resumable snapshot together with the localized question."""
        request = self.request
        request.transition("awaiting_user")
        await self.record(
            "awaiting_user",
            {
                "kind": kind,
                "question": question,
                "action": action,
                "remaining": remaining,
                "inputs": [asdict(item) for item in request.inputs],
                "intent": request.intents[-1].json() if request.intents else None,
                "attempts": request.attempts(),
            },
        )

    async def finish(self, status: Status, result: JsonObject) -> None:
        """Commit the final structured result before any candidate text is published."""
        self.request.transition(status)
        self.request.result = result
        await self.record("result", result)


def restore(pending: PendingRequest, item: Input) -> RequestContext:
    """Restore immutable inputs and previous results for another turn of the same request."""
    data = pending.payload
    raw_inputs = data.get("inputs")
    raw_attempts = data.get("attempts")
    stored = data.get("intent")
    if (
        not isinstance(raw_inputs, list)
        or not raw_inputs
        or not isinstance(raw_attempts, list)
    ):
        raise RequestError("Invalid stored request continuation")
    inputs: list[Input] = []
    for entry in raw_inputs:
        row = object_value(entry)
        message = row.get("message")
        normalized = row.get("normalized")
        source = row.get("source", "stt")
        if not isinstance(message, str) or not isinstance(normalized, str):
            raise RequestError("Invalid stored request input")
        inputs.append(Input(message, normalized, "text" if source == "text" else "stt"))
    objective = []
    if isinstance(stored, dict):
        intent = object_value(stored).copy()
        original_request = intent.pop("request", None)
        if not isinstance(original_request, str):
            raise RequestError("Invalid stored request objective")
        objective.append(parse_intent(original_request, intent))
    return RequestContext(
        pending.request_id,
        [*inputs, item],
        pending.max_replans,
        status="awaiting_user",
        intents=objective,
        earlier_attempts=cast(list[JsonObject], raw_attempts),
        replan_count=pending.replan_count,
    )
