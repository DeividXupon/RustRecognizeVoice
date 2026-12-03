"""Shared Kilo Gateway endpoint, credentials and status messages."""

import os
import re

import httpx

from xupon.bootstrap.regional import message
from xupon.storage import configuration
from xupon.storage.provider_details import (
    ProviderFailure,
    ProviderResponse,
    read_error_response,
)

URL = "https://ai-gateway.kilo.ai/api/v1/chat/completions"
FREE_QUOTA_MESSAGE = "Rate limit exceeded for free models. Please try again later."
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
        if isinstance(error, dict):
            if error.get("message") == FREE_QUOTA_MESSAGE:
                return "kilo.quota"
            metadata = error.get("metadata")
            if (
                isinstance(metadata, dict)
                and metadata.get("limit_source") == "upstream_provider_shared_pool"
                and metadata.get("provider_error_code") == "tpm_rate_limit_exceeded"
            ):
                return "kilo.shared_token_limit"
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
    details: ProviderResponse, error: object = None, *, retry_after: str = ""
) -> ProviderFailure:
    """Classify a Kilo failure while retaining the captured error body."""
    http_status = details["http_status"]
    raw_code: object = error.get("code") if isinstance(error, dict) else None
    code = raw_code if type(raw_code) is int and 100 <= raw_code <= 599 else None
    status = code if http_status == 200 and code is not None else http_status
    details["reason"] = http_error_key(status, error)
    if code is not None:
        details["provider_code"] = code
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
    """Keep the error response and classify its gateway envelope if present."""
    details = await read_error_response(response)
    body = details.get("body")
    return error_diagnostic(
        details,
        body.get("error") if isinstance(body, dict) else None,
        retry_after=response.headers.get("Retry-After", ""),
    )
