"""Resolve grounded context and propose typed understanding, policies and evaluations."""

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import cast

from xupon.bootstrap.regional import regional
from xupon.conversation.ports import HistoryItem
from xupon.conversation.requests import prompts
from xupon.conversation.requests.contracts import (
    ContextResolution,
    Evaluation,
    Input,
    JsonObject,
    Policy,
    Reference,
    ReferenceSource,
    RequestContext,
    RequestError,
    StructuredIntent,
    object_value,
    strings,
)
from xupon.conversation.requests.effect_grounding import calendar_date_answer
from xupon.conversation.requests.schemas import (
    CONTEXT_SCHEMA,
    CONTEXT_TOPIC_CHARACTERS,
    EVALUATION_SCHEMA,
    INTENT_SCHEMA,
    checked,
    parse_evaluation,
    parse_intent,
    parse_policy,
    policy_schema,
)
from xupon.conversation.routing.contracts import RoutingError, StructuredModel, ToolSpec
from xupon.conversation.routing.recovery import apply_edits, can_recover

HISTORY_LIMIT = 25
# The limit counts characters of each accepted utterance/reply excerpt.
HISTORY_EXCERPT = 1000
# Leave room for the current utterance, summary and schemas in the provider payload.
HISTORY_BYTES = 24 * 1024
_PROTECTED = re.compile(
    r"\d+(?:[.,:/-]\d+)*|\b(?:não|nao|nem|nunca|sem|not|no|never|without|don['’]t|"
    r"hoje|amanhã|amanha|ontem|today|tomorrow|yesterday)\b",
    re.IGNORECASE,
)
_UNBOUND_REFERENCE = re.compile(
    r"\b(?:dele|dela|disso|daquele|daquela|him|hers|theirs|its)\b", re.IGNORECASE
)
_KEYBOARD_FOLLOW_UP = re.compile(
    r"^\s*(?:e|and|corrija|retifique|atualize|correct|update)\b|"
    r"\b(?:lá|ali|anterior|últim[oa]|ultim[oa]|mesm[oa]s?|"
    r"same|previous|last|there)\b",
    re.IGNORECASE,
)
_ASKS_DATE = re.compile(
    r"\b(?:qual (?:é a |a )?data|que data|qual dia|que dia|informe a data|"
    r"which date|what date|which day|what day)\b",
    re.IGNORECASE,
)
_CONNECTORS = frozenset(
    "a o ao aos as os algum alguma um uma de do da dos das em no na nos nas "
    "aos ao para por the a an of in for to of at".split()
)


def _content_words(text: str) -> list[str]:
    """Keep the substantive wording of the user predicate in its original order."""
    return [
        word for word in re.findall(r"\w+", text.casefold()) if word not in _CONNECTORS
    ]


def _remove_phrase(text: str, phrase: str) -> str:
    """Remove one full grounded phrase for comparison without matching inside words."""
    return re.sub(
        r"(?<!\w)" + re.escape(phrase.casefold()) + r"(?!\w)", " ", text, count=1
    )


def _same_request(source: str, resolved: str, refs: Sequence[Reference]) -> bool:
    """Check that context expands referents while retaining the user's original predicate."""
    before, after = source.casefold(), resolved.casefold()
    for ref in refs:
        after = _remove_phrase(after, ref.value)
        if _remove_phrase(after, ref.reference) == after:
            before = _remove_phrase(before, ref.reference)
    return _content_words(before) == _content_words(after)


def history_pairs(
    history: Sequence[HistoryItem], owners: Mapping[str, str], owner: str
) -> list[JsonObject]:
    """Return eligible paired excerpts in chronological order, ignoring unscoped records."""
    pairs: dict[str, JsonObject] = {}
    for entry in history:
        ident = entry.get("turn_id")
        if ident is None or not owner or owners.get(ident) != owner:
            continue
        if entry["role"] == "user":
            pairs[ident] = {"id": ident, "question": entry["text"][:HISTORY_EXCERPT]}
        elif ident in pairs:
            pairs[ident]["answer"] = entry["text"][:HISTORY_EXCERPT]
    selected = []
    remaining = HISTORY_BYTES
    for candidate in reversed(list(pairs.values())[-HISTORY_LIMIT:]):
        width = len(json.dumps(candidate, ensure_ascii=False).encode())
        if width > remaining:
            break
        selected.append(candidate)
        remaining -= width
    return list(reversed(selected))


def writer_messages(value: object) -> list[HistoryItem]:
    """Project approved model history to the writer's original role and text interface."""
    messages: list[HistoryItem] = []
    if isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict):
                role, text = entry.get("role"), entry.get("text")
                if isinstance(text, str) and role in ("user", "model"):
                    messages.append({"role": role, "text": text[:HISTORY_EXCERPT]})
    return messages


def _evidence_text(record: JsonObject) -> str:
    """Join only the safe textual evidence fields of an eligible interaction."""
    return " ".join(str(record.get(key, "")) for key in ("question", "answer"))


def parse_context(
    data: JsonObject,
    item: Input,
    history: Sequence[JsonObject],
    summary: str,
    pending: JsonObject | None,
    *,
    uncertain: bool = False,
) -> ContextResolution:
    """Accept a contextual rewrite only with eligible references and intact protected wording."""
    root = checked(data, CONTEXT_SCHEMA)
    resolved = cast(str, root["resolved_message"]).strip()
    edits = cast(list[object], root.get("transcript_edits", []))
    if edits and not uncertain:
        raise RequestError("Transcript is not marked uncertain")
    try:
        corrected = apply_edits(item.normalized, edits)
    except RoutingError as error:
        raise RequestError("Transcript edit lacks local evidence") from error
    context = object_value(root["relevant_context"])
    sources = {str(record["id"]): _evidence_text(record) for record in history}
    history_ids = strings(context["history_ids"])
    if not set(history_ids) <= sources.keys() or len(history_ids) != len(
        set(history_ids)
    ):
        raise RequestError("Resolver selected ineligible history")
    by_kind = {
        "conversation_history": {ident: sources[ident] for ident in history_ids},
        "session_summary": {"summary": summary},
        "pending_request": {"pending": str(pending or "")},
    }
    refs = tuple(
        Reference(
            ref["reference"],
            ref["value"],
            cast(ReferenceSource, ref["source"]),
            ref["source_id"],
        )
        for ref in cast(list[dict[str, str]], root["resolved_references"])
    )
    for ref in refs:
        evidence = by_kind[ref.source].get(ref.source_id, "")
        if (
            ref.reference.casefold() not in corrected.casefold()
            or ref.value.casefold() not in evidence.casefold()
            or ref.value.casefold() not in resolved.casefold()
        ):
            raise RequestError("Resolver produced an ungrounded reference")
    pending_match = bool(root["resumes_pending"]) and pending is not None
    if not pending_match and not _same_request(corrected, resolved, refs):
        raise RequestError("Contextual rewrite changed the request predicate")
    protected = _PROTECTED.findall(item.normalized.casefold())
    protected_resolution = resolved.casefold()
    for ref in refs:
        without_value = _remove_phrase(protected_resolution, ref.value)
        protected_resolution = (
            without_value
            if _remove_phrase(without_value, ref.reference) != without_value
            else protected_resolution.replace(
                ref.value.casefold(), ref.reference.casefold(), 1
            )
        )
    resulting = _PROTECTED.findall(protected_resolution)
    if (
        not resolved
        or protected != resulting
        and (not pending_match or bool(protected))
    ):
        raise RequestError("Resolver changed protected transcript details")
    if (
        edits
        and not refs
        and not pending_match
        and corrected.casefold() != resolved.casefold()
    ):
        raise RequestError("Reformulation goes beyond its checked transcript edits")
    label = cast(str, context.get("current_topic", ""))
    topic = label if len(label) <= CONTEXT_TOPIC_CHARACTERS else ""
    if topic and not any(
        topic.casefold() in text.casefold()
        for text in (
            corrected,
            summary,
            *(sources[ident] for ident in history_ids),
            str(pending or ""),
        )
    ):
        topic = ""
    return ContextResolution(
        item.message,
        resolved,
        refs,
        topic,
        history_ids,
        strings(root["unresolved_references"]),
        pending_match,
        tuple(object_value(edit) for edit in edits),
    )


class Semantics:
    """Run the configured model with a distinct schema and payload at each stage."""

    def __init__(
        self,
        model: StructuredModel,
        protect: Callable[[JsonObject], Awaitable[JsonObject]] | None = None,
    ) -> None:
        """Reuse the configured transport and its provider fallback chain."""
        self.model = model
        self.protect = protect

    async def _ask(
        self,
        operation: str,
        system: str,
        payload: JsonObject,
        schema: JsonObject,
    ) -> JsonObject:
        """Apply the credential boundary to both sides of each structured operation."""
        if self.protect is not None:
            payload = await self.protect(payload)
            if payload.get("truncated") is True:
                raise RequestError("Request stage evidence exceeds the payload limit")
        result = await self.model.complete_structured(
            operation, system, payload, schema
        )
        return await self.protect(result) if self.protect is not None else result

    async def resolve(
        self,
        item: Input,
        history: Sequence[JsonObject],
        summary: str,
        pending: JsonObject | None,
        *,
        uncertain: bool = False,
    ) -> ContextResolution:
        """Project an isolated utterance locally or resolve context with the model."""
        uncertain = uncertain and can_recover(item.normalized)
        if not history and not summary and pending is None and not uncertain:
            return ContextResolution(
                item.message,
                item.normalized,
                unresolved_references=tuple(
                    dict.fromkeys(_UNBOUND_REFERENCE.findall(item.normalized))
                ),
            )
        payload: JsonObject = {
            "original_message": item.message,
            "normalized_message": item.normalized,
            "history": list(history),
            "session_summary": summary,
            "pending_request": pending,
            "recognition_uncertain": uncertain,
        }
        data = await self._ask(
            "context_resolver", prompts.RESOLVE, payload, CONTEXT_SCHEMA
        )
        try:
            resolution = parse_context(
                data, item, history, summary, pending, uncertain=uncertain
            )
        except RequestError as error:
            context = data.get("relevant_context")
            claimed = context.get("history_ids") if isinstance(context, dict) else None
            resolution = ContextResolution(
                item.message,
                item.normalized,
                history_ids=tuple(
                    str(row["id"])
                    for row in history
                    if isinstance(claimed, list) and row["id"] in claimed
                ),
                validation_error=str(error),
            )
            if pending and data.get("resumes_pending") is True:
                repaired = await self._ask(
                    "context_resolver",
                    prompts.RESOLVE
                    + "\nThe proposed reference was rejected. Return normalized_message verbatim, "
                    "without resolved_references or transcript_edits. Decide resumes_pending again.",
                    payload,
                    CONTEXT_SCHEMA,
                )
                try:
                    resolution = parse_context(
                        repaired, item, history, summary, pending
                    )
                except RequestError:
                    pass
        if (
            item.source == "text"
            and not resolution.resumes_pending
            and pending
            and pending.get("kind") == "clarify"
            and _ASKS_DATE.search(str(pending.get("question", "")))
            and calendar_date_answer(item.normalized)
        ):
            resolution = replace(resolution, resumes_pending=True)
        if (
            item.source == "text"
            and not resolution.history_ids
            and history
            and (
                resolution.validation_error
                or resolution.unresolved_references
                or _KEYBOARD_FOLLOW_UP.search(item.normalized)
            )
        ):
            # A rejected rewrite leaves the literal request in place. Its recent keyboard
            # context can still inform the goal and the reply without authorizing an effect.
            return replace(
                resolution, history_ids=tuple(str(row["id"]) for row in history[-2:])
            )
        return resolution

    async def understand(
        self,
        resolution: ContextResolution,
        history: Sequence[JsonObject],
        summary: str,
        pending: JsonObject | None,
    ) -> StructuredIntent:
        """Create the requested objective using only eligible and relevant conversation excerpts."""
        data = await self._ask(
            "understand_intent",
            prompts.UNDERSTAND,
            {
                **resolution.json(),
                "history": [
                    record
                    for record in history
                    if record["id"] in resolution.history_ids
                ],
                "session_summary": summary,
                "pending_request": pending if resolution.resumes_pending else None,
            },
            INTENT_SCHEMA,
        )
        return parse_intent(resolution.resolved_message, data)

    async def decide(
        self,
        request: RequestContext,
        tools: Sequence[ToolSpec],
        permissions: JsonObject,
        *,
        validation_feedback: str = "",
    ) -> Policy:
        """Ask how to advance the goal with only the installed capabilities."""
        evidence = request.resolutions[-1]
        schema = policy_schema(tools)
        result = await self._ask(
            "decide_policy",
            prompts.POLICY,
            {
                "original_message": evidence.original_message,
                "initial_message": request.inputs[0].message,
                "normalized_message": request.inputs[-1].normalized,
                "structured_intent": request.intents[-1].json(),
                "relevant_context": evidence.json()["relevant_context"],
                "history": request.history,
                "unresolved_references": list(evidence.unresolved_references),
                "tools": [tool.as_mcp() for tool in tools],
                "permissions": permissions,
                "prior_attempts": request.attempts(),
                "remaining_replans": request.max_replans - request.replan_count,
                "speech_language": regional().speech_language,
                **(
                    {"validation_feedback": validation_feedback}
                    if validation_feedback
                    else {}
                ),
            },
            schema,
        )
        return parse_policy(result, schema)

    async def evaluate(
        self,
        request: RequestContext,
        *,
        candidate: str | None,
    ) -> Evaluation:
        """Assess a strategy or an unpublished candidate against the original objective."""
        intent = request.intents[-1]
        payload: JsonObject = {
            "original_message": request.inputs[0].message,
            "structured_intent": intent.json(),
            "history": request.history,
            "attempts": [
                {"number": attempt.get("number"), "results": attempt.get("results", [])}
                for attempt in request.attempts()
            ],
            "candidate": candidate,
        }
        result = await self._ask(
            "evaluate_result", prompts.EVALUATE, payload, EVALUATION_SCHEMA
        )
        try:
            return parse_evaluation(result, len(intent.explicit_requirements))
        except RequestError as error:
            payload["validation_feedback"] = str(error)
        result = await self._ask(
            "evaluate_result", prompts.EVALUATE, payload, EVALUATION_SCHEMA
        )
        return parse_evaluation(result, len(intent.explicit_requirements))
