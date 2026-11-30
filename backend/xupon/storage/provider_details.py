"""Capture and sanitize failed provider responses for the local activity log."""

import json
import math
import re
from collections.abc import Iterator
from typing import TypedDict

from httpx import (
    HTTPError,
    HTTPStatusError,
    RequestError,
    Response,
    ResponseNotRead,
    TimeoutException,
)
from requests import HTTPError as RequestsHTTPError
from requests import RequestException, Response as RequestsResponse, Timeout
from websockets.exceptions import ConnectionClosed


ERROR_BODY_BYTES = 64 * 1024
REDACTED = "[REDACTED]"
SECRET_LABELS = (
    r"(?:authorization|proxy[-_]?authorization|api[-_]?key|xi?[-_]api[-_]key|"
    r"(?:(?:access|refresh|id)[-_]?)?token|(?:client[-_]?)?secret|password|private[-_]?key|"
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
    transport_error: str
    transport_message: str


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
        if secret:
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


def payload_details(
    raw: bytes | str, *, credentials: tuple[str, ...] = (), truncated: bool = False
) -> ProviderResponse:
    """Keep a provider's error payload as JSON or text within the diagnostic budget."""
    details: ProviderResponse = {}
    if not raw:
        return details
    if isinstance(raw, str):
        raw = raw.encode("utf-8", errors="replace")
    truncated = truncated or len(raw) > ERROR_BODY_BYTES
    text = raw[:ERROR_BODY_BYTES].decode("utf-8", errors="replace")
    try:
        value: object = json.loads(text, parse_float=_finite_number, parse_constant=str)
        details["body"] = _redact(value, credentials)
    except (ValueError, RecursionError):
        details["body"] = _redact_text(text, credentials)
    if truncated:
        details["truncated"] = True
    return details


def response_body(
    response: Response, raw: bytes, *, truncated: bool = False
) -> ProviderResponse:
    """Record HTTP status and an error body while masking request credentials."""
    return {
        "http_status": response.status_code,
        **payload_details(raw, credentials=_credentials(response), truncated=truncated),
    }


def read_sync_error_response(
    response: Response | RequestsResponse, *, credentials: tuple[str, ...] = ()
) -> ProviderResponse:
    """Read a synchronous error body before the response stream closes."""
    body = bytearray()
    truncated = False
    try:
        chunks = (
            response.iter_bytes()
            if isinstance(response, Response)
            else response.iter_content(chunk_size=ERROR_BODY_BYTES)
        )
        for chunk in chunks:
            remaining = ERROR_BODY_BYTES - len(body)
            body.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True
                break
    except (HTTPError, RequestException):
        truncated = bool(body)
    if isinstance(response, Response):
        return response_body(response, bytes(body), truncated=truncated)
    return {
        "http_status": response.status_code,
        **payload_details(bytes(body), credentials=credentials, truncated=truncated),
    }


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
        if isinstance(failure, RequestsHTTPError) and failure.response is not None:
            request = failure.response.request
            credentials = (
                tuple(
                    value.split(None, 1)[-1]
                    for name, value in request.headers.items()
                    if SECRET_NAME.fullmatch(name)
                    and isinstance(value, str)
                    and value.strip()
                )
                if request is not None
                else ()
            )
            http = read_sync_error_response(failure.response, credentials=credentials)
            http["reason"] = "http_error"
            return http
        if isinstance(failure, (TimeoutError, TimeoutException, Timeout)):
            return {"reason": "timeout"}
        if isinstance(failure, ConnectionClosed):
            details: ProviderResponse = {
                "reason": "connection_error",
                "transport_error": type(failure).__name__,
            }
            if failure.rcvd is not None:
                details["provider_code"] = failure.rcvd.code
                details.update(payload_details(failure.rcvd.reason))
            return details
        if isinstance(failure, RequestError):
            details = {
                "reason": "connection_error",
                "transport_error": type(failure).__name__,
            }
            # HTTPX connection messages may include a URL. Request metadata belongs outside this log.
            if (message := error_message(str(failure))) and "://" not in message:
                details["transport_message"] = message
            return details
        if isinstance(failure, RequestException):
            return {
                "reason": "connection_error",
                "transport_error": type(failure).__name__,
            }
    return None


def error_message(message: str) -> str:
    """Keep a bounded, redacted diagnostic string for a local or reported failure."""
    return _redact_text(message[:2048], ()).strip()


def record_failure(details: ProviderDetails, error: BaseException) -> None:
    """Record the upstream failure or fall back to the application's error message."""
    if response := failure_response(error):
        details["response"] = response
    if (
        "body" not in details.get("response", {})
        and not isinstance(error, (HTTPError, RequestException))
        and (text := error_message(str(error)))
    ):
        details["local_error"] = text
