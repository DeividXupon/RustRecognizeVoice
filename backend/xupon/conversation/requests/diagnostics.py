"""Project request exceptions into user-visible terminal notices."""

from xupon.bootstrap.regional import message
from xupon.conversation.ports import AnswerError
from xupon.conversation.requests.contracts import JsonObject
from xupon.storage.provider_details import error_message, failure_response


def failure_notice(error: Exception) -> JsonObject:
    """Expose presentable exception details without including provider bodies or local data."""
    detail = error_message(str(error)) if isinstance(error, AnswerError) else ""
    if not detail:
        detail = message("request.failure_type", code=type(error).__name__)
    response = failure_response(error) or {}
    if (status := response.get("http_status")) is not None and 400 <= status <= 599:
        detail += f"\nHTTP {status}"
    return {"event": "notice", "message": detail, "error": True}
