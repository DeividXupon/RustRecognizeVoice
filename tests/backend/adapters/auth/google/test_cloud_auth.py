"""Behavior tests for cloud auth."""

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
from google.auth.exceptions import DefaultCredentialsError
from xupon.adapters.auth.google.credentials import (
    CloudAuthError,
    GoogleAuth,
    SharedGoogleCredentials,
    _load_adc,
)


class AuthTests(unittest.TestCase):
    def test_uses_installation_adc_and_ignores_cloud_sdk_profile(self) -> None:
        """Given a Cloud SDK profile and credentials saved by the dashboard,
        When the worker resolves ADC without an explicit override,
        Then it loads the installation file and fails if only the SDK profile exists.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sdk = root / "sdk"
            local = root / "data/dashboard/google/application_default_credentials.json"
            sdk.mkdir()
            local.parent.mkdir(parents=True)
            for path, marker in (
                (sdk / local.name, "sdk-fixture"),
                (local, "installation-fixture"),
            ):
                path.write_text(
                    json.dumps(
                        {
                            "type": "authorized_user",
                            "client_id": marker,
                            "client_secret": "synthetic",
                            "refresh_token": "synthetic",
                        }
                    ),
                    encoding="utf-8",
                )
            with patch.dict(
                os.environ,
                {"XUPON_ROOT": str(root), "CLOUDSDK_CONFIG": str(sdk)},
                clear=True,
            ):
                credentials, _ = _load_adc(scopes=["scope"])
                self.assertEqual(credentials.client_id, "installation-fixture")
                with patch.dict(
                    os.environ,
                    {"GOOGLE_APPLICATION_CREDENTIALS": str(sdk / local.name)},
                ):
                    credentials, _ = _load_adc(scopes=["scope"])
                    self.assertEqual(credentials.client_id, "sdk-fixture")
                local.unlink()
                with self.assertRaises(DefaultCredentialsError):
                    _load_adc(scopes=["scope"])

    def create(self, loader: Mock) -> GoogleAuth:
        """Create a credential cache with a synthetic loader and register its cleanup."""
        auth = GoogleAuth(adc_loader=loader)
        self.addCleanup(auth.close)
        return auth

    def test_adc_token_is_cached_with_expiry_across_threads(self) -> None:
        """Given a Google credential resolver,
        When several threads use the installation's application credentials,
        Then they share the token until refresh is due.

        Source: docs/guides/providers.md#connect-gemini-on-google-cloud
        """
        credentials = Mock(
            token="private-token",
            expiry=datetime.fromtimestamp(time.time() + 3600, timezone.utc).replace(
                tzinfo=None
            ),
        )
        loader = Mock(return_value=(credentials, None))
        auth = self.create(loader)
        outputs = []
        threads = [
            threading.Thread(target=lambda: outputs.append(auth.access_token()))
            for _ in range(10)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(1)
        self.assertEqual(outputs, ["private-token"] * 10)
        loader.assert_called_once()
        credentials.refresh.assert_called_once()

    def test_adc_refresh_failure_does_not_expose_credentials(self) -> None:
        """Given a Google credential resolver,
        When explicit application credentials fail,
        Then authentication fails under the selected identity.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L42-L54
        """
        credentials = Mock(
            token="adc-token",
            expiry=datetime.fromtimestamp(time.time() + 3600, timezone.utc),
        )
        auth = self.create(Mock(return_value=(credentials, "project")))
        self.assertEqual(auth.access_token(), "adc-token")
        credentials.refresh.assert_called_once()
        failing = Mock(refresh=Mock(side_effect=RuntimeError("private-token")))
        loader = Mock(return_value=(failing, "p"))
        bad = self.create(loader)
        with self.assertRaises(CloudAuthError) as error:
            bad.access_token()
        self.assertNotIn("private-token", str(error.exception))
        loader.assert_called_once()

    def test_valid_cached_token_is_not_blocked_by_background_refresh(self) -> None:
        """Given a Google credential resolver,
        When a background refresh is pending,
        Then a still-valid cached token remains available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L56-L75
        """
        refreshing, release = threading.Event(), threading.Event()
        calls = 0

        def refresh(_request):
            nonlocal calls
            calls += 1
            if calls == 1:
                credentials.token = "current-token"
                credentials.expiry = datetime.fromtimestamp(
                    time.time() + 30, timezone.utc
                )
            else:
                refreshing.set()
                release.wait(2)
                credentials.token = "new-token"
                credentials.expiry = datetime.fromtimestamp(
                    time.time() + 3600, timezone.utc
                )

        credentials = Mock(refresh=refresh)
        auth = self.create(Mock(return_value=(credentials, None)))
        try:
            self.assertEqual(auth.access_token(), "current-token")
            self.assertTrue(refreshing.wait(1))
            start = time.monotonic()
            self.assertEqual(auth.access_token(), "current-token")
            self.assertLess(time.monotonic() - start, 0.1)
        finally:
            release.set()

    def test_expired_or_invalid_tokens_are_rejected_without_exposing_values(
        self,
    ) -> None:
        """Given a Google credential resolver,
        When a token is invalid or expired,
        Then it is rejected without exposing its contents.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L77-L82
        """
        for value, expiry in (
            ("private token", time.time() + 3600),
            ("secret", time.time() - 1),
        ):
            credentials = Mock(
                token=value, expiry=datetime.fromtimestamp(expiry, timezone.utc)
            )
            auth = self.create(Mock(return_value=(credentials, None)))
            with self.assertRaises(CloudAuthError) as error:
                auth.access_token()
            self.assertNotIn(value, str(error.exception))

    def test_grpc_credentials_use_current_cache_and_keep_quota_project(self) -> None:
        """Given a Google credential resolver,
        When a gRPC client requests credentials,
        Then it uses the current token cache and retains the quota project.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L84-L90
        """
        auth = Mock(access_token=Mock(side_effect=["initial-token", "rotated-token"]))
        credentials = SharedGoogleCredentials(auth, "xupon-project")
        headers = {}
        credentials.before_request(
            None, "POST", "https://speech.googleapis.com", headers
        )
        self.assertEqual(headers["authorization"], "Bearer rotated-token")
        self.assertEqual(headers["x-goog-user-project"], "xupon-project")

    @patch("xupon.adapters.auth.google.credentials.get_google_auth")
    @patch("google.cloud.speech_v1.SpeechClient")
    def test_smart_speech_reuses_client_until_explicit_shutdown(
        self, client: Mock, auth: Mock
    ) -> None:
        """Given a Google credential resolver,
        When multiple recognition turns share a client,
        Then the client stays open until explicit shutdown.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L94-L105
        """
        from xupon.adapters.stt.google.recognizer import GoogleSpeech

        auth.return_value.access_token.return_value = "private-token"
        api = GoogleSpeech("xupon-test-project", smart_turn=True)
        first = api.client()
        self.assertIs(api.client(), first)
        client.assert_called_once()
        api.close()
        api.close()
        first.transport.close.assert_called_once()
        with self.assertRaises(RuntimeError):
            api.client()


class AsyncAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_token_uses_cache_and_cancellation_does_not_break_shared_refresh(
        self,
    ) -> None:
        """Given multiple async consumers of Google credentials,
        When one waiter cancels during refresh,
        Then the shared refresh completes and other waiters can use its token.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L109-L126
        """
        started, release = threading.Event(), threading.Event()

        def refresh(_request):
            started.set()
            release.wait(2)

        auth = GoogleAuth(
            adc_loader=Mock(
                return_value=(
                    Mock(
                        refresh=refresh,
                        token="cached-token",
                        expiry=datetime.fromtimestamp(time.time() + 3600, timezone.utc),
                    ),
                    None,
                )
            )
        )
        try:
            task = asyncio.create_task(auth.token())
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            release.set()
            self.assertEqual(await auth.token(), "cached-token")
        finally:
            release.set()
            auth.close()
