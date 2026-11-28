"""The google-auth credential methods used by the worker (unannotated in the SDK)."""

from collections.abc import Mapping, MutableMapping
from datetime import datetime
from typing import Protocol

class _RefreshRequest(Protocol):
    """HTTP transport callback used by the installed SDK during token refresh."""

    def __call__(self, url: str, method: str = ..., body: bytes | None = ...,
                 headers: Mapping[str, str] | None = ..., timeout: float | None = ...,
                 **options: object) -> object: ...

class Credentials:
    """Synchronous credential interface used by the Speech gRPC transport."""

    token: str | None
    expiry: datetime | None
    _quota_project_id: str | None

    def __init__(self) -> None: ...
    def refresh(self, request: _RefreshRequest) -> None: ...
    def apply(self, headers: MutableMapping[str, str], token: str | None = ...) -> None: ...
    def before_request(self, request: object, method: str, url: str, headers: MutableMapping[str, str]) -> None: ...
