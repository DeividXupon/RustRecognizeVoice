"""Shared Kilo Gateway endpoint, credentials and status messages."""

import json
import os
import re

import httpx

from xupon.bootstrap.regional import message
from xupon.storage import configuration
from xupon.storage.provider_details import ProviderFailure, ProviderResponse

URL = "https://ai-gateway.kilo.ai/api/v1/chat/completions"
FREE_QUOTA_MESSAGE = "Rate limit exceeded for free models. Please try again later."
ERROR_BODY_BYTES = 8192
TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")


def api_key() -> str:
    """Use the process override, a private dashboard key or anonymous access, in that order."""
    key = os.environ.get("KILO_API_KEY")
    if not key:
        try:
            with configuration.KILO_API_KEY_FILE.open(encoding="utf8") as source:
                key = source.read(4097)
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeError):
            raise ValueError(message("kilo.auth")) from None
    key = key.strip()
    if not re.fullmatch(r"[!-~]{1,4096}", key):
        raise ValueError(message("kilo.auth"))
    return key


def http_error_key(status: int, error: object = None) -> str:
    """Translate gateway failures without forwarding provider text or credentials."""
    if status == 429:
        if isinstance(error, dict) and error.get("message") == FREE_QUOTA_MESSAGE:
            return "kilo.quota"
        return "kilo.rate_limited"
    code = {
        400: "config",
        401: "auth",
        402: "billing",
        403: "auth",
        404: "config",
    }.get(status, "unavailable")
    return f"kilo.{code}"


def error_diagnostic(
    http_status: int, error: object = None, *, retry_after: str = ""
) -> ProviderFailure:
    """Project an HTTP or stream failure onto safe diagnostic fields."""
    raw_code: object = error.get("code") if isinstance(error, dict) else None
    code = raw_code if type(raw_code) is int and 100 <= raw_code <= 599 else None
    status = code if http_status == 200 and code is not None else http_status
    details: ProviderResponse = {
        "reason": http_error_key(status, error),
        "http_status": http_status,
    }
    if code is not None:
        details["provider_code"] = code
    if isinstance(error, dict):
        selected: dict[str, object] = {}
        if code is not None:
            selected["code"] = code
        raw_message: object = error.get("message")
        if raw_message in (FREE_QUOTA_MESSAGE, "Provider returned error"):
            selected["message"] = raw_message
        metadata = error.get("metadata")
        if isinstance(metadata, dict):
            source: object = metadata.get("limit_source")
            if source in ("upstream_provider_shared_pool", "upstream_provider_account"):
                selected["metadata"] = {"limit_source": source}
        if selected:
            details["body"] = {"error": selected}
    retry_after = retry_after.strip()
    if len(retry_after) <= 6 and retry_after.isascii() and retry_after.isdigit():
        details["retry_after_s"] = int(retry_after)
    return ProviderFailure(details)


def token_usage(value: object) -> dict[str, int]:
    """Keep the standard nonnegative integer token counts from the gateway."""
    if not isinstance(value, dict):
        return {}
    return {
        field: count
        for field in TOKEN_FIELDS
        if type(count := value.get(field)) is int and count >= 0
    }


def completion_diagnostic(
    finish_reason: str,
    usage: dict[str, int],
    message_fields: dict[str, object] | None = None,
) -> ProviderResponse:
    """Preserve a Kilo completion's wire fields with an explicitly selected result."""
    choice: dict[str, object] = {"finish_reason": finish_reason}
    if message_fields is not None:
        choice["message"] = message_fields
    body: dict[str, object] = {"choices": [choice]}
    if usage:
        body["usage"] = usage
    return {"http_status": 200, "body": body}


async def response_failure(response: httpx.Response) -> ProviderFailure:
    """Read a bounded error envelope and retain only the selected numeric evidence."""
    error: object = None
    body = bytearray()
    try:
        async for chunk in response.aiter_bytes(chunk_size=ERROR_BODY_BYTES):
            if len(body) + len(chunk) > ERROR_BODY_BYTES:
                break
            body.extend(chunk)
        else:
            data: object = json.loads(body)
            if isinstance(data, dict):
                error = data.get("error")
    except (ValueError, RecursionError, httpx.HTTPError):
        pass
    return error_diagnostic(
        response.status_code, error, retry_after=response.headers.get("Retry-After", "")
    )
