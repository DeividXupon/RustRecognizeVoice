"""Stored identity, notification and session records shared by household features."""

from typing import NotRequired, TypedDict, TypeGuard


class NotificationState(TypedDict):
    """The subscribed topic and durable confirmation metadata for one person."""
    topic: str
    status: NotRequired[str]
    confirmed_at: NotRequired[int]
    confirmation_source: NotRequired[str]


class NotificationProfile(TypedDict):
    """Profile fields needed to schedule or confirm a notification test."""
    id: str
    name: str
    notifications: NotificationState


class TestState(TypedDict, total=False):
    """Technical state of the outstanding delivery test, isolated from profile Markdown."""
    topic: str
    status: str
    scheduled_for: int
    test_id: str


def is_test_state(value: object) -> TypeGuard[TestState]:
    """Check persisted technical fields before comparing a receipt or scheduling by its timestamp."""
    return (isinstance(value, dict)
            and all(key not in value or isinstance(value[key], str) for key in ("topic", "status", "test_id"))
            and ("scheduled_for" not in value or type(value["scheduled_for"]) is int))


class Profile(NotificationProfile):
    """Markdown front matter. Older profiles may lack enrollment recordings and a verifier."""

    version: int
    speaker_ids: list[str]
    readings: NotRequired[list[dict[str, str]]]
    secret_verifier: NotRequired[dict[str, str] | None]


class SessionState(TypedDict, total=False):
    """Pending identity prompts expire with the conversation that initiated the operation."""

    calendar_request: dict[str, object]
    calendar_prompt: str
    author_suggestion: str
    notification_request: dict[str, object]
    notification_person: str
    notification_suggestion: str | None
    notification_prompt: str
    updated_at: float


def is_live_session(value: object, now: float) -> TypeGuard[SessionState]:
    """Only resume well-formed identity requests written in the previous 24 hours."""
    if not isinstance(value, dict):
        return False
    updated = value.get("updated_at")
    suggestion = value.get("notification_suggestion")
    return (isinstance(updated, (int, float)) and not isinstance(updated, bool) and now - 86400 < updated <= now
            and (suggestion is None or isinstance(suggestion, str))
            and all(key not in value or isinstance(value[key], str) for key in
                    ("calendar_prompt", "author_suggestion", "notification_person", "notification_prompt"))
            and all(key not in value or isinstance(value[key], dict) for key in
                    ("calendar_request", "notification_request")))


class AuthorizedCall(TypedDict):
    """Verified tool arguments and original wording needed to resume exactly one protected operation."""

    name: str
    args: dict[str, object]
    question: str
    previous: str
    id: NotRequired[str]


def is_authorized_call(value: object) -> TypeGuard[AuthorizedCall]:
    """Require usable tool arguments and preserved request text before resuming a verified call."""
    return (isinstance(value, dict) and isinstance(value.get("args"), dict)
            and all(isinstance(value.get(key), str) for key in ("name", "question", "previous"))
            and ("id" not in value or isinstance(value["id"], str)))
