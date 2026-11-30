"""Capture and sanitize failed provider responses for the local activity log."""

import json
import math
import re
from collections.abc import Iterator
from typing import TypedDict

from httpx import (
    HTTPError,
    HTTPStatusError,
    Response,
    ResponseNotRead,
    TimeoutException,
)

from xupon.conversation.routing.contracts import RoutingError

ERROR_BODY_BYTES = 64 * 1024
REDACTED = "[REDACTED]"
SECRET_LABELS = (
    r"(?:authorization|proxy[-_]?authorization|api[-_]?key|x[-_]api[-_]key|"
    r"(?:(?:access|refresh|id)[-_]?)?token|client[-_]?secret|password|private[-_]?key|"
    r"(?:set[-_]?)?cookie)"
)
SECRET_NAME = re.compile(SECRET_LABELS, re.IGNORECASE)
SECRET_FIELD = re.compile(
    rf'(?<![\w-])((?:["\'])?{SECRET_LABELS}(?:["\'])?\s*[:=]\s*)'
    r'("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|(?:Bearer\s+)?[^\s,&;]+)',
    re.IGNORECASE,
)
BEARER = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")


class ProviderResponse(TypedDict, total=False):
    """Status, response body and local observations about validation."""

    reason: str
    http_status: int
    provider_code: int
    retry_after_s: int
    body: object
    truncated: bool
    validation: dict[str, object]


class ProviderDetails(TypedDict, total=False):
    """Diagnostic information for a service call, including calls with no transport."""

    operation: str
    response: ProviderResponse
    local_error: str


class ProviderFailure(Exception):
    """Attach safe transport evidence as the cause of an application error."""

    def __init__(self, response: ProviderResponse) -> None:
        """Keep the exception message stable while carrying diagnostics separately."""
        super().__init__(response.get("reason", "provider_error"))
        self.response = response


def _credentials(response: Response) -> tuple[str, ...]:
    """Find only credentials sent to this provider, without retaining request headers."""
    try:
        headers = response.request.headers
    except RuntimeError:
        return ()
    values = [value for name, value in headers.items() if SECRET_NAME.fullmatch(name)]
    return tuple(value.split(None, 1)[-1] for value in values if value.strip())


def _redact_text(text: str, credentials: tuple[str, ...]) -> str:
    """Mask credential strings even inside upstream diagnostic text."""
    # Redact the actual credential before looking for tokens in free-form text.
    for secret in credentials:
        text = text.replace(secret, REDACTED)
    text = BEARER.sub(r"\g<1>[REDACTED]", text)
    return SECRET_FIELD.sub(_redact_field, text)


def _redact_field(match: re.Match[str]) -> str:
    """Retain the surrounding quotes of a credential embedded in text."""
    first = match[2][0]
    quote = first if first in "\"'" else ""
    return f"{match[1]}{quote}{REDACTED}{quote}"


def _redact(value: object, credentials: tuple[str, ...]) -> object:
    """Preserve the response structure while masking credential-bearing fields."""
    if isinstance(value, dict):
        return {
            _redact_text(key, credentials): REDACTED
            if SECRET_NAME.fullmatch(key)
            else _redact(item, credentials)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, credentials) for item in value]
    return _redact_text(value, credentials) if isinstance(value, str) else value


def _finite_number(text: str) -> float | str:
    """Keep unrepresentable floating-point values as text for the dashboard JSON API."""
    value = float(text)
    return value if math.isfinite(value) else text


def response_body(
    response: Response, raw: bytes, *, truncated: bool = False
) -> ProviderResponse:
    """Keep an error body as JSON or text, within the per-call byte budget."""
    details: ProviderResponse = {"http_status": response.status_code}
    if not raw:
        return details
    truncated = truncated or len(raw) > ERROR_BODY_BYTES
    text = raw[:ERROR_BODY_BYTES].decode("utf-8", errors="replace")
    credentials = _credentials(response)
    try:
        value: object = json.loads(text, parse_float=_finite_number, parse_constant=str)
        details["body"] = _redact(value, credentials)
    except (ValueError, RecursionError):
        details["body"] = _redact_text(text, credentials)
    if truncated:
        details["truncated"] = True
    return details


async def read_error_response(response: Response) -> ProviderResponse:
    """Read at most the error byte budget from buffered or streaming HTTP responses."""
    body = bytearray()
    truncated = False
    try:
        async for chunk in response.aiter_bytes():
            remaining = ERROR_BODY_BYTES - len(body)
            body.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True
                break
    except HTTPError:
        truncated = bool(body)
    return response_body(response, bytes(body), truncated=truncated)


def _causes(error: BaseException) -> Iterator[BaseException]:
    """Walk explicit causes without following unrelated implicit exceptions."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield current
        current = current.__cause__


def failure_response(error: BaseException) -> ProviderResponse | None:
    """Resolve explicit adapter diagnostics or capture a buffered HTTP failure."""
    for failure in _causes(error):
        if isinstance(failure, ProviderFailure):
            return failure.response
        if isinstance(failure, HTTPStatusError):
            try:
                body = failure.response.content
            except ResponseNotRead:
                body = b""
            return {"reason": "http_error", **response_body(failure.response, body)}
        if isinstance(failure, (TimeoutError, TimeoutException)):
            return {"reason": "timeout"}
    return None


def routing_error_message(error: BaseException) -> str | None:
    """Keep the router's validation message when it did not report a service failure."""
    if type(error) is RoutingError:
        return _redact_text(str(error)[:2048], ())
    return None
