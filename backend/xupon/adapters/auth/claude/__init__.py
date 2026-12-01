"""Authenticate Claude Messages requests and retain sanitized provider failures."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import NoReturn

import httpx

from xupon.adapters.auth._bearer.credentials import api_key
from xupon.bootstrap.regional import message
from xupon.storage import configuration
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    response_body,
)

ENDPOINT = "https://api.anthropic.com/v1/messages"


@asynccontextmanager
async def messages(
    client: httpx.AsyncClient,
    payload: dict[str, object],
    error: type[Exception],
    seconds: int,
) -> AsyncIterator[httpx.Response]:
    """Resolve the installation credential and bound the whole Messages request in seconds."""
    key = api_key("anthropic", configuration.ANTHROPIC_API_KEY_FILE)
    if not key:
        raise error(message("claude.auth")) from ProviderFailure(
            {"reason": "missing_key"}
        )
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    try:
        async with (
            asyncio.timeout(seconds),
            client.stream("POST", ENDPOINT, json=payload, headers=headers) as response,
        ):
            if not response.is_success:
                reason = {
                    400: "config",
                    401: "auth",
                    402: "billing",
                    403: "auth",
                    404: "config",
                    429: "rate_limited",
                }.get(response.status_code, "unavailable")
                raise error(message("claude." + reason)) from ProviderFailure(
                    {"reason": reason, **await read_error_response(response)}
                )
            yield response
    except (TimeoutError, httpx.TimeoutException) as cause:
        raise error(message("claude.timeout")) from cause
    except httpx.HTTPError as cause:
        raise error(message("claude.unavailable")) from cause


def invalid(
    response: httpx.Response, body: bytes, error: type[Exception], reason: str
) -> NoReturn:
    """Attach the returned body after masking any echoed request credentials."""
    raise error(message("claude.unavailable")) from ProviderFailure(
        {"reason": reason, **response_body(response, body)}
    )


def record(
    response: httpx.Response, body: bytes, error: type[Exception]
) -> dict[str, object]:
    """Decode a Messages object or surface malformed JSON and in-band error events."""
    try:
        data: object = json.loads(body)
    except (ValueError, RecursionError):
        invalid(response, body, error, "invalid_json")
    if not isinstance(data, dict) or data.get("type") == "error" or data.get("error"):
        invalid(response, body, error, "provider_error")
    return data


def usage_counts(raw: object) -> dict[str, int]:
    """Map cumulative Messages input and output counters to activity metrics."""
    if not isinstance(raw, dict):
        return {}
    return {
        label: count
        for key, label in (
            ("input_tokens", "promptTokenCount"),
            ("output_tokens", "candidatesTokenCount"),
        )
        if type(count := raw.get(key)) is int and count >= 0
    }
