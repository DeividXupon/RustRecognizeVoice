"""Validate complete policy prefixes and correct malformed proposals before dispatch."""

from collections.abc import Sequence
from dataclasses import replace
from typing import cast

from xupon.conversation.requests.actions import ApprovedAction, active, grounded_action
from xupon.conversation.requests.checkpoints import Checkpoints
from xupon.conversation.requests.contracts import (
    Action,
    JsonObject,
    Policy,
    PolicyError,
    RequestError,
)
from xupon.conversation.requests.semantics import Semantics
from xupon.conversation.routing.contracts import (
    RouterUnavailable,
    RoutingError,
    ToolSpec,
)
from xupon.conversation.routing.state import Lease
from xupon.storage.provider_details import error_message


def _continue_plan(policy: Policy, remaining: Sequence[Action]) -> Policy:
    """Preserve the remaining steps of a resumed request and keep its reply last."""
    if not remaining:
        return policy
    steps = tuple(step for step in policy.steps if step.decision != "respond")
    suffix = tuple(
        step for step in remaining if step.decision != "respond" and step not in steps
    )
    reply = next(
        (step for step in (*policy.steps, *remaining) if step.decision == "respond"),
        None,
    )
    actions = steps + suffix
    return replace(policy, steps=actions + (reply,) if reply else actions)


class PolicyPlanner:
    """Bind one request's model plans to its tools, authorization rules and active turn."""

    def __init__(
        self,
        semantics: Semantics,
        checkpoints: Checkpoints,
        lease: Lease,
        tools: Sequence[ToolSpec],
    ) -> None:
        """Retain the same contracts for both an initial proposal and a correction."""
        self.semantics, self.checkpoints, self.lease, self.tools = (
            semantics,
            checkpoints,
            lease,
            tools,
        )
        self.request = checkpoints.request

    def prepare(
        self, step: Action, *, locally_authorized: bool = False
    ) -> ApprovedAction:
        """Prove a quoted instruction and retain any existing authorized effect key."""
        request = self.request
        selected = grounded_action(
            step,
            self.tools,
            [item.normalized for item in request.inputs],
            request.resolutions[-1].resolved_message,
            action_intended=request.intents[-1].intent in {"action", "mixed"},
            locally_authorized=locally_authorized,
        )
        if request.resolutions[-1].transcript_edits and selected.tool.effect != "read":
            raise RequestError("A transcript repair cannot authorize an effect")
        if locally_authorized and selected.tool.effect != "read":
            for attempt in reversed(request.attempts()):
                for result in cast(list[JsonObject], attempt["results"]):
                    if (
                        result.get("operation_key") == selected.tool.operation_key
                        and isinstance(source_key := result.get("source_key"), str)
                        and source_key
                    ):
                        return replace(selected, source_key=source_key)
        return selected

    def _prefix(
        self, policy: Policy, confirmed: str | None, *, trusted_first: bool
    ) -> dict[int, ApprovedAction]:
        """Validate the executable prefix before an effect, clarification or reply."""
        active(self.lease)
        validated = {}
        for index, step in enumerate(policy.steps):
            if step.decision in {"respond", "clarify"}:
                break
            selected = self.prepare(
                step, locally_authorized=trusted_first and index == 0
            )
            validated[index] = selected
            if (
                selected.tool.confirmation_required
                and confirmed != selected.tool.operation_key
            ):
                break
        return validated

    async def plan(
        self,
        permissions: JsonObject,
        initial: Policy | None,
        remaining: Sequence[Action],
        confirmed: str | None,
    ) -> tuple[Policy, dict[int, ApprovedAction]]:
        """Correct one invalid proposal before counting a strategy or dispatching a tool."""
        if initial is not None:
            policy = _continue_plan(initial, remaining)
            return policy, self._prefix(policy, confirmed, trusted_first=True)

        async def propose(
            feedback: str = "",
        ) -> tuple[Policy, dict[int, ApprovedAction]]:
            """Keep the same user scope and check every proposed executable action."""
            policy = await self.semantics.decide(
                self.request, self.tools, permissions, validation_feedback=feedback
            )
            policy = _continue_plan(policy, remaining)
            return policy, self._prefix(policy, confirmed, trusted_first=False)

        try:
            return await propose()
        except RouterUnavailable:
            raise
        except (PolicyError, RoutingError) as error:
            active(self.lease)
            detail = error_message(str(error)) or type(error).__name__
            await self.checkpoints.record(
                "stage_failure",
                {"code": type(error).__name__, "reason": detail, "retrying": True},
            )
        active(self.lease)
        return await propose(detail)
