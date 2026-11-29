"""Define the diagnostic fields allowed in persisted service calls."""

from typing import TypedDict

from httpx import HTTPStatusError, TimeoutException


class ProviderResponse(TypedDict, total=False):
    """Status and a selected JSON view of the service response."""

    reason: str
    http_status: int
    provider_code: int
    retry_after_s: int
    body: dict[str, object]


class ProviderDetails(TypedDict, total=False):
    """Diagnostic information for a service call, including calls with no transport."""

    operation: str
    response: ProviderResponse


class ProviderFailure(Exception):
    """Attach safe transport evidence as the cause of an application error."""

    def __init__(self, response: ProviderResponse) -> None:
        """Carry a stable reason and selected numeric fields, without a remote body."""
        super().__init__(response.get("reason", "provider_error"))
        self.response = response


def failure_response(error: BaseException) -> ProviderResponse | None:
    """Resolve an adapter's diagnostic or project safe fields from a transport error."""
    cause = error.__cause__
    if isinstance(cause, ProviderFailure):
        return cause.response
    for failure in (error, cause):
        if isinstance(failure, HTTPStatusError):
            return {"reason": "http_error", "http_status": failure.response.status_code}
        if isinstance(failure, (TimeoutError, TimeoutException)):
            return {"reason": "timeout"}
    return None
