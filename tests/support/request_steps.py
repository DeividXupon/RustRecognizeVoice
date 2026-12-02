"""Synthetic values used to exercise the semantic request contracts."""

from collections import deque


def intent(goal, kind="information_retrieval"):
    """Build one complete fixture objective."""
    return dict(
        goal=goal,
        intent=kind,
        explicit_requirements=[goal],
        entities={},
        constraints=[],
        preferences=[],
        implicit_inferences=[],
    )


def policy(decision, action, *, remaining=()):
    """Build a typed strategy that may include an ordered suffix."""
    return dict(
        decision=decision,
        action=action,
        remaining_actions=list(remaining),
        ambiguity=dict(blocking=decision == "clarify", missing_required_information=[]),
        assumptions=[],
        risk=dict(action_risk="low", wrong_assumption_cost="low"),
        reason="Fixture strategy",
    )


def lookup(query, source):
    """Choose a public read using the production tool name and arguments."""
    return policy(
        "execute_tool",
        dict(tool="consultar_web", arguments={"consulta": query}, source_quote=source),
    )


def assessment(satisfied, *, replan=False, supported=None):
    """Report exactly one tested requirement as met or unmet."""
    return dict(
        goal_satisfied=satisfied,
        requirements_satisfied=[0] if satisfied else [],
        unmet_requirements=[] if satisfied else [0],
        reason="Evidence checked",
        can_replan=replan,
        decision="replan" if replan else "finalize",
        feedback="Find a useful source" if replan else "",
        candidate_supported=satisfied if supported is None else supported,
    )


def resolved(text, *, ids=(), refs=(), topic="", resumes=False):
    """Represent an adapter response for context resolution."""
    return dict(
        resolved_message=text,
        resolved_references=list(refs),
        relevant_context=dict(current_topic=topic, history_ids=list(ids)),
        unresolved_references=[],
        resumes_pending=resumes,
    )


class ScriptedModel:
    """Record each phase projection and return evidence selected by a test."""

    def __init__(self, *responses):
        """Arrange expected model calls in order."""
        self.calls = []
        self.responses = deque(responses)

    async def complete_structured(self, operation, system, payload, schema):
        """Return the stage's configured response, failing at a mismatched stage."""
        self.calls.append((operation, payload))
        expected, result = self.responses.popleft()
        if operation != expected:
            raise AssertionError((operation, expected))
        return result

    async def aclose(self):
        """Close the fixture without accessing an external service."""
