"""Advance a request by evaluated strategies and release only checked replies."""

import json
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from dataclasses import asdict, replace
from typing import cast

from xupon.bootstrap.regional import message
from xupon.conversation.requests.actions import (
    ActionRunner,
    ApprovedAction,
    active,
    grounded_action,
)
from xupon.conversation.requests.checkpoints import Checkpoints
from xupon.conversation.requests.contracts import (
    Action,
    Evaluation,
    Iteration,
    JsonObject,
    Policy,
    RequestError,
    Status,
)
from xupon.conversation.requests.execution import (
    ToolOutcome,
    domain_context,
    tool_metadata,
)
from xupon.conversation.requests.semantics import Semantics
from xupon.conversation.routing.contracts import ToolSpec
from xupon.conversation.routing.execution import StreamItem, Writer
from xupon.features.people.workflow import SecretRequired

# Candidates must be fully evaluated before synthesis. Limit voice text by characters.
VOICE_CANDIDATE_LIMIT = 8000


def localized(key: str, **fields: object) -> str:
    """Resolve the speech wording for state transitions and bounded failure replies."""
    return message("request." + key, spoken=True, **fields)


def local_evaluation(size: int, satisfied: bool, reason: str) -> Evaluation:
    """Describe a proven receipt or a local failure without relying on model output."""
    indexes = tuple(range(size))
    return Evaluation(
        satisfied,
        indexes if satisfied else (),
        () if satisfied else indexes,
        reason,
        False,
        "finalize",
        "",
        satisfied,
    )


class AgentLoop:
    """Execute plans until evidence proves completion or access to a new strategy ends."""

    def __init__(
        self,
        semantics: Semantics,
        checkpoints: Checkpoints,
        runner: ActionRunner,
        tools: Sequence[ToolSpec],
        writer: Writer,
        on_intent: Callable[[str], None],
    ) -> None:
        """Reuse the pinned request limits and currently installed execution ports."""
        self.semantics, self.checkpoints, self.runner = semantics, checkpoints, runner
        self.tools, self.writer, self.on_intent = tools, writer, on_intent
        self.request = checkpoints.request
        self.partial_candidate = ""
        self.receipts: list[str] = []
        self.confirmed: str | None = None
        self.resume_suffix: tuple[Action, ...] = ()
        self.private_suffix: list[JsonObject] = []
        self.had_progress = any(
            result.get("effect") in {"mutation", "destructive", "control"}
            and result.get("status") in {"success", "partial"}
            for attempt in self.request.earlier_attempts
            for result in cast(list[JsonObject], attempt["results"])
        )

    def prepare(
        self, step: Action, *, locally_authorized: bool = False
    ) -> ApprovedAction:
        """Resolve an eligible tool and prove its quoted request before dispatch."""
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
        self,
        policy: Policy,
        *,
        trusted_first: bool,
    ) -> dict[int, ApprovedAction]:
        """Check the entire executable prefix before dispatching its first effect."""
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
                and self.confirmed != selected.tool.operation_key
            ):
                break
        return validated

    async def _candidate(self, focus: str) -> str:
        """Ask the writer for a bounded response and keep its output private."""
        request = self.request
        results = [
            data
            for attempt in request.attempts()
            for data in cast(list[JsonObject], attempt["results"])
        ]
        evidence: JsonObject = {
            "focus": focus,
            "request_goal": request.intents[-1].goal,
            "requirements": list(request.intents[-1].explicit_requirements),
            "constraints": list(request.intents[-1].constraints),
            "preferences": list(request.intents[-1].preferences),
            "outcomes": results,
        }
        safe_evidence = await self.checkpoints.journal.protect(evidence)
        if safe_evidence.get("truncated") is True:
            raise RequestError("Writer evidence exceeds the payload limit")
        chunks: list[str] = []
        size = VOICE_CANDIDATE_LIMIT
        started = time.monotonic()
        stream = self.writer(request.intents[-1].request, safe_evidence)
        async with aclosing(stream):
            async for chunk in stream:
                active(self.runner.lease)
                size -= len(chunk)
                if size < 0:
                    raise RequestError("Candidate exceeds voice output limit")
                chunks.append(chunk)
        protected = await self.checkpoints.journal.protect(
            {"message": "".join(chunks).strip()}
        )
        candidate = protected.get("message")
        if not isinstance(candidate, str) or not candidate:
            raise RequestError("The writer returned an empty response")
        await self.checkpoints.record(
            "candidate", {"message": candidate}, started=started
        )
        return candidate

    async def _assess(self, attempt: Iteration, candidate: str | None) -> Evaluation:
        """Commit the assessment before it affects replanning or publication."""
        active(self.runner.lease)
        started = time.monotonic()
        evaluation = await self.semantics.evaluate(self.request, candidate=candidate)
        active(self.runner.lease)
        results = [
            result
            for prior in self.request.attempts()
            for result in cast(list[JsonObject], prior["results"])
        ]
        if (
            evaluation.goal_satisfied
            and results
            and all(
                result.get("status") not in {"success", "partial"} for result in results
            )
        ):
            evaluation = local_evaluation(
                len(self.request.intents[-1].explicit_requirements),
                False,
                "missing_tool_evidence",
            )
        self.had_progress |= bool(evaluation.requirements_satisfied)
        await self.checkpoints.record("evaluation", evaluation.json(), started=started)
        attempt.evaluation = evaluation
        if candidate and evaluation.candidate_supported:
            self.partial_candidate = candidate
        return evaluation

    async def _suspend(
        self,
        kind: str,
        question: str,
        selected: ApprovedAction | None,
        remaining: Sequence[Action],
    ) -> str:
        """Bind a follow-up to this request and publish the smallest needed question."""
        await self.checkpoints.suspend(
            kind,
            question,
            action={
                "decision": "execute_tool",
                "action": {
                    "tool": selected.tool.call.name,
                    "arguments": selected.tool.call.arguments,
                    "source_quote": selected.source_quote,
                },
            }
            if selected
            else None,
            remaining=[asdict(step) for step in remaining],
        )
        self.on_intent("clarify")
        return question

    async def _finalize(self, text: str, satisfied: bool) -> str:
        """Record the result and allow speech only for the live request."""
        active(self.runner.lease)
        status: Status = (
            "completed"
            if satisfied
            else "partially_completed"
            if self.had_progress or self.partial_candidate
            else "failed"
        )
        await self.checkpoints.finish(status, {"type": "response", "message": text})
        self.runner.lease.completed = True
        active(self.runner.lease)
        return text

    async def stream(
        self, initial: Policy | None = None
    ) -> AsyncGenerator[StreamItem, None]:
        """Run each validated plan, maintaining a single replan count across turns."""
        request, checkpoints = self.request, self.checkpoints
        requirements = request.intents[-1].explicit_requirements
        permissions = {
            "speaker_recognized": bool(self.runner.people and self.runner.people.actor),
            "feature_authorization_required": True,
            "tool_policies": {tool.name: tool_metadata(tool) for tool in self.tools},
            "environment": domain_context(self.tools),
        }
        while True:
            active(self.runner.lease)
            if request.status != "executing":
                await checkpoints.transition("deciding")
            trusted_first = initial is not None
            policy = initial or await self.semantics.decide(
                request, self.tools, permissions
            )
            initial = None
            active(self.runner.lease)
            if self.resume_suffix:
                additional = tuple(
                    step for step in self.resume_suffix if step not in policy.steps
                )
                if additional and policy.steps[-1].decision == "respond":
                    policy = Policy(
                        (*policy.steps[:-1], *additional, policy.steps[-1]),
                        policy.ambiguity,
                        policy.assumptions,
                        policy.risk,
                        policy.reason,
                    )
                elif additional:
                    policy = Policy(
                        (*policy.steps, *additional),
                        policy.ambiguity,
                        policy.assumptions,
                        policy.risk,
                        policy.reason,
                    )
                self.resume_suffix = ()
            attempt = Iteration(request.replan_count + 1, policy)
            request.iterations.append(attempt)
            await checkpoints.record("policy", policy.json())
            prepared_steps = self._prefix(policy, trusted_first=trusted_first)
            if request.status != "executing":
                await checkpoints.transition("executing")
            focus = ""
            for index, step in enumerate(policy.steps):
                active(self.runner.lease)
                remaining = policy.steps[index + 1 :]
                if step.decision == "respond":
                    focus = str(step.action["focus"])
                    continue
                if step.decision == "clarify":
                    yield await self._suspend(
                        "clarify", str(step.action["question"]), None, remaining
                    )
                    return
                selected = prepared_steps[index]
                if (
                    selected.tool.confirmation_required
                    and self.confirmed != selected.tool.operation_key
                ):
                    prompt = localized(
                        "confirm",
                        tool=selected.tool.call.name,
                        arguments=json.dumps(
                            selected.tool.call.arguments, ensure_ascii=False
                        ),
                    )
                    yield await self._suspend("confirm", prompt, selected, remaining)
                    return
                self.confirmed = None
                self.on_intent("tool")
                selected_stream = self.runner.run(selected)
                sealed = bool(self.runner.people and self.runner.people.authorized_call)
                operation_succeeded = False
                try:
                    async with aclosing(selected_stream):
                        async for item in selected_stream:
                            if not isinstance(item, ToolOutcome):
                                yield item
                                continue
                            attempt.results.append(
                                {
                                    "tool": selected.tool.call.name,
                                    "effect": selected.tool.effect,
                                    "arguments": selected.tool.call.arguments,
                                    "operation_key": selected.tool.operation_key,
                                    "source_key": selected.source_key,
                                    "status": item.status,
                                    "data": item.data,
                                    "error_code": item.error_code,
                                }
                            )
                            operation_succeeded = item.status == "success"
                            if (
                                item.status in {"success", "partial"}
                                and selected.tool.effect != "read"
                            ):
                                self.had_progress = True
                            if item.receipt and item.status != "clarify":
                                self.receipts.append(item.receipt)
                            if item.status == "clarify":
                                kind = (
                                    "clarify"
                                    if item.data.get("status") == "ambiguous"
                                    else "identity"
                                )
                                yield await self._suspend(
                                    kind, item.receipt, selected, remaining
                                )
                                return
                except SecretRequired:
                    self.private_suffix = [asdict(action) for action in remaining]
                    await checkpoints.suspend(
                        "private",
                        localized("identity"),
                        action=None,
                        remaining=self.private_suffix,
                    )
                    raise
                finally:
                    if sealed:
                        self.runner.discard_private_grant()
                if sealed and not operation_succeeded:
                    break
            await checkpoints.transition("evaluating")
            # Domain receipts are evidence of simple committed operations and local controls.
            if (
                len(policy.steps) == len(attempt.results) == len(self.receipts) == 1
                and attempt.results[0]["status"] == "success"
                and len(requirements) <= 1
            ):
                evaluation = local_evaluation(
                    len(requirements), True, "verified_domain_receipt"
                )
                attempt.evaluation = evaluation
                await checkpoints.record("evaluation", evaluation.json())
                yield await self._finalize(self.receipts[0], True)
                return
            if trusted_first and len(policy.steps) == len(self.receipts) == 1:
                assessment = local_evaluation(
                    len(requirements), False, "verified_domain_limitation"
                )
                attempt.evaluation = assessment
                await checkpoints.record("evaluation", assessment.json())
                yield await self._finalize(self.receipts[0], False)
                return
            if attempt.results:
                evaluation = await self._assess(attempt, None)
                if evaluation.can_replan and request.replan_count < request.max_replans:
                    request.replan_count += 1
                    await checkpoints.transition("replanning")
                    continue
            self.on_intent("answer")
            candidate = await self._candidate(focus)
            evaluation = await self._assess(attempt, candidate)
            if evaluation.goal_satisfied:
                yield await self._finalize(candidate, True)
                return
            if evaluation.can_replan and request.replan_count < request.max_replans:
                request.replan_count += 1
                await checkpoints.transition("replanning")
                continue
            yield await self.partial()
            return

    async def partial(self) -> str:
        """Report proven effects and evaluated partial information with its limitation."""
        portions = [self.partial_candidate] if self.partial_candidate else self.receipts
        text = " ".join(
            (
                *portions,
                localized("partial" if portions or self.had_progress else "failed"),
            )
        )
        return await self._finalize(text, False)
