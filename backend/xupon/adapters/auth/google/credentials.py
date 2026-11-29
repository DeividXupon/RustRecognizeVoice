"""Cache and refresh Google application credentials outside the audio capture loop."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from datetime import datetime, timezone
from typing import Protocol

import google.auth
from google.auth.credentials import Credentials as GoogleCredentials
from google.auth.exceptions import DefaultCredentialsError
from google.auth.transport.requests import Request

from xupon.adapters.auth.google.paths import credential_path
from xupon.bootstrap.regional import message as localized


class AdcLoader(Protocol):
    """Discover credentials scoped to the Google services used by this worker."""

    def __call__(self, *, scopes: list[str]) -> tuple[GoogleCredentials, str | None]:
        """Return the credentials and optional default project for the requested scopes."""
        ...


class CloudAuthError(RuntimeError):
    """A public authentication failure that excludes tokens and raw provider messages."""


def _load_adc(*, scopes: list[str]) -> tuple[GoogleCredentials, str | None]:
    """Load the selected file directly to keep Google SDK discovery out of startup."""
    credentials, project = google.auth.load_credentials_from_file(
        str(credential_path()), scopes=scopes
    )
    return credentials, project


class SharedGoogleCredentials(GoogleCredentials):
    """Expose the shared token cache through the synchronous credential interface used by gRPC."""

    def __init__(self, auth: GoogleAuth, quota_project: str | None = None) -> None:
        """Bind the shared cache and optional quota project for this transport."""
        super().__init__()
        self.auth = auth
        self._quota_project_id = quota_project
        self.token = auth.access_token()

    def refresh(self, request: object) -> None:
        """Refresh the transport token through the shared cache."""
        self.token = self.auth.access_token()

    def before_request(
        self, request: object, method: str, url: str, headers: MutableMapping[str, str]
    ) -> None:
        """Apply the current shared token to outgoing request headers."""
        self.apply(headers, token=self.auth.access_token())


def _token(value: object) -> str:
    """Validate token length and reject whitespace without exposing the credential in errors."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 16384
        or any(c.isspace() for c in value)
    ):
        raise CloudAuthError(localized("credentials.invalid_google_token"))
    return value


def _expiry(value: datetime | None) -> float:
    """Convert provider expiry to epoch seconds. Recheck credentials without expiry after five minutes."""
    if value is None:
        # Recheck credentials conservatively when the issuer supplies no expiry.
        return time.time() + 300
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


class GoogleAuth:
    """Coordinate foreground token access and background refresh under one shared lock."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        adc_loader: AdcLoader = _load_adc,
        refresh_margin: float = 120,
    ) -> None:
        """Configure the credential loader and refresh margin in seconds."""
        self.clock = clock
        self.adc_loader = adc_loader
        self.refresh_margin = refresh_margin
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self.credentials: GoogleCredentials | None = None
        self._value: str | None = None
        self.expires_at = 0.0
        self.last_error = ""

    @property
    def source(self) -> str:
        """Identify the credential source in benchmark diagnostics after ADC is loaded."""
        return "adc" if self.credentials is not None else "pending"

    def _refresh_locked(self) -> None:
        """Discover the credential source once and publish a token only when its expiry is usable."""
        try:
            if self.credentials is None:
                try:
                    self.credentials, _ = self.adc_loader(
                        scopes=["https://www.googleapis.com/auth/cloud-platform"]
                    )
                except (DefaultCredentialsError, OSError):
                    key = "credentials.connect_google_in_dashboard"
                    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
                        key = "credentials.invalid_application_default_credentials_check_google"
                    raise CloudAuthError(localized(key)) from None
            request = Request()

            def bounded_request(
                url: str,
                method: str = "GET",
                body: bytes | None = None,
                headers: Mapping[str, str] | None = None,
                timeout: float | None = 10,
                **options: object,
            ) -> object:
                """Keep a slow credential refresh within the ten-second network budget."""
                return request(
                    url,
                    method=method,
                    body=body,
                    headers=headers,
                    timeout=min(timeout or 10, 10),
                    **options,
                )

            self.credentials.refresh(bounded_request)
            value, expires_at = (
                _token(self.credentials.token),
                _expiry(self.credentials.expiry),
            )
            if expires_at <= self.clock() + 5:
                raise CloudAuthError(
                    localized("credentials.your_google_token_expired_check_your")
                )
            self._value, self.expires_at = value, expires_at
            self.last_error = ""
        except CloudAuthError:
            raise
        except Exception:
            raise CloudAuthError(
                localized("credentials.unable_to_renew_google_credentials_check")
            ) from None

    def access_token(self) -> str:
        """Return a valid cached token immediately or refresh it while holding the cache lock."""
        # A valid token lets capture proceed while the refresh thread is on the network.
        if (
            not self.stopped.is_set()
            and self._value
            and self.expires_at > self.clock() + 5
        ):
            self.warmup()
            return self._value
        with self.lock:
            if self.stopped.is_set():
                raise CloudAuthError(
                    localized("credentials.the_google_authentication_client_is_closed")
                )
            if self._value is None or self.expires_at <= self.clock() + 5:
                self._refresh_locked()
            value = self._value
        self.warmup()
        assert value is not None
        return value

    async def token(self) -> str:
        """Obtain a token off the event loop so caller cancellation leaves shared refresh undisturbed."""
        # Cancelling a caller must leave the shared credential refresh running.
        return await asyncio.to_thread(self.access_token)

    def warmup(self) -> None:
        """Start at most one background refresh thread."""
        if self.stopped.is_set() or (self.thread and self.thread.is_alive()):
            return
        with self.lock:
            if self.stopped.is_set() or (self.thread and self.thread.is_alive()):
                return
            self.thread = threading.Thread(
                target=self._background, name="google-auth-refresh", daemon=True
            )
            self.thread.start()

    def _background(self) -> None:
        """Refresh before expiry and back off temporarily after a provider failure."""
        while not self.stopped.is_set():
            with self.lock:
                remaining = self.expires_at - self.clock()
                if remaining <= self.refresh_margin:
                    try:
                        self._refresh_locked()
                    except CloudAuthError as error:
                        self.last_error = str(error)
                        delay = 30.0
                    else:
                        delay = max(
                            1, self.expires_at - self.clock() - self.refresh_margin
                        )
                else:
                    delay = remaining - self.refresh_margin
            self.stopped.wait(min(delay, 300))

    def close(self) -> None:
        """Signal shutdown and briefly wait for the refresh thread."""
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=0.2)


_shared: GoogleAuth | None = None
_shared_lock = threading.Lock()


def get_google_auth() -> GoogleAuth:
    """Return a process-wide cache and replace a previously closed instance."""
    global _shared
    with _shared_lock:
        if _shared is None or _shared.stopped.is_set():
            _shared = GoogleAuth()
        return _shared
