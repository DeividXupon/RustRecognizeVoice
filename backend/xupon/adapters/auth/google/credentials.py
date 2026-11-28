"""Cache and refresh Google application credentials outside the audio capture loop."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

import google.auth
from google.auth.credentials import Credentials as GoogleCredentials
from google.auth.exceptions import DefaultCredentialsError
from google.auth.transport.requests import Request

from xupon.bootstrap.regional import message as localized


class AdcLoader(Protocol):
    """Discover credentials scoped to the Google services used by this worker."""

    def __call__(self, *, scopes: list[str]) -> tuple[GoogleCredentials, str | None]:
        """Return the credentials and optional default project for the requested scopes."""
        ...


class CloudAuthError(RuntimeError):
    """A public authentication failure that excludes tokens and raw provider messages."""


def _load_adc(*, scopes: list[str]) -> tuple[GoogleCredentials, str | None]:
    """Resolve application-default credentials, skipping the cloud metadata probe when WSL has no local ADC."""
    # WSL can use the existing gcloud login. Skip GCE metadata probing when local ADC is absent.
    try:
        wsl = "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        wsl = False
    adc = Path(os.environ.get("CLOUDSDK_CONFIG", str(Path.home() / ".config/gcloud"))) / "application_default_credentials.json"
    if wsl and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not adc.is_file():
        raise DefaultCredentialsError(localized("credentials.local_application_default_credentials_are_not"))
    credentials, project = google.auth.default(scopes=scopes)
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

    def before_request(self, request: object, method: str, url: str, headers: MutableMapping[str, str]) -> None:
        """Apply the current shared token to outgoing request headers."""
        self.apply(headers, token=self.auth.access_token())


def _token(value: object) -> str:
    """Validate token length and reject whitespace without exposing the credential in errors."""
    if not isinstance(value, str) or not value or len(value) > 16384 or any(c.isspace() for c in value):
        raise CloudAuthError(localized("credentials.invalid_google_credentials_check_your_gcloud"))
    return value


def _expiry(value: datetime | str | None) -> float:
    """Convert provider expiry to UTC epoch seconds. Recheck credentials without expiry after five minutes."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value is None:
        # Recheck credentials conservatively when the issuer supplies no expiry.
        return time.time() + 300
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _gcloud_credentials() -> tuple[str, float]:
    """Read a bounded CLI credential response and return the token and expiry."""
    executable = shutil.which("gcloud")
    if executable is None:
        path = Path.home() / ".local/bin/gcloud"
        executable = str(path) if path.is_file() else None
    if executable is None:
        raise CloudAuthError(localized("credentials.install_gcloud_and_run_gcloud_auth"))
    result = subprocess.run(
        [executable, "config", "config-helper", "--format=json(credential.access_token,credential.token_expiry)", "--quiet"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=15,
    )
    if result.returncode:
        raise CloudAuthError(localized("credentials.google_authentication_is_unavailable_run_gcloud"))
    credential = json.loads(result.stdout)["credential"]
    return _token(credential["access_token"]), _expiry(credential["token_expiry"])


class GoogleAuth:
    """Coordinate foreground token access and background refresh under one shared lock."""
    def __init__(self, *, clock: Callable[[], float] = time.time, adc_loader: AdcLoader = _load_adc,
                 cli_loader: Callable[[], tuple[str, float]] = _gcloud_credentials, refresh_margin: float = 120) -> None:
        """Configure the credential sources and refresh margin in seconds."""
        self.clock = clock
        self.adc_loader = adc_loader
        self.cli_loader = cli_loader
        self.refresh_margin = refresh_margin
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self.credentials: GoogleCredentials | None = None
        self.discovered = False
        self.source = "pending"
        self._value: str | None = None
        self.expires_at = 0.0
        self.last_error = ""

    def _refresh_locked(self) -> None:
        """Discover the credential source once and publish a token only when its expiry is usable."""
        try:
            if not self.discovered:
                try:
                    self.credentials, _ = self.adc_loader(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                    self.source = "adc"
                except DefaultCredentialsError:
                    if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
                        raise CloudAuthError(localized("credentials.invalid_application_default_credentials_check_google")) from None
                    self.source = "gcloud"
                self.discovered = True
            if self.credentials is not None:
                request = Request()

                def bounded_request(url: str, method: str = "GET", body: bytes | None = None,
                                    headers: Mapping[str, str] | None = None, timeout: float | None = 10,
                                    **options: object) -> object:
                    """Keep a slow credential refresh within the ten-second network budget."""
                    return request(url, method=method, body=body, headers=headers,
                                   timeout=min(timeout or 10, 10), **options)

                self.credentials.refresh(bounded_request)
                value, expires_at = _token(self.credentials.token), _expiry(self.credentials.expiry)
            else:
                value, expires_at = self.cli_loader()
                value = _token(value)
            if expires_at <= self.clock() + 5:
                raise CloudAuthError(localized("credentials.your_google_token_expired_check_your"))
            self._value, self.expires_at = value, expires_at
            self.last_error = ""
        except CloudAuthError:
            raise
        except Exception:
            raise CloudAuthError(localized("credentials.unable_to_renew_google_credentials_check")) from None

    def access_token(self) -> str:
        """Return a valid cached token immediately or refresh it while holding the cache lock."""
        # A valid token lets capture proceed while the refresh thread is on the network.
        if not self.stopped.is_set() and self._value and self.expires_at > self.clock() + 5:
            self.warmup()
            return self._value
        with self.lock:
            if self.stopped.is_set():
                raise CloudAuthError(localized("credentials.the_google_authentication_client_is_closed"))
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
            self.thread = threading.Thread(target=self._background, name="google-auth-refresh", daemon=True)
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
                        delay = max(1, self.expires_at - self.clock() - self.refresh_margin)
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
