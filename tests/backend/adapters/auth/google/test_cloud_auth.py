"""Behavior tests for cloud auth."""

import asyncio
from datetime import datetime, timezone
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
    @patch.dict("os.environ", {}, clear=True)
    @patch("xupon.adapters.auth.google.credentials.google.auth.default")
    @patch("xupon.adapters.auth.google.credentials.Path.is_file", return_value=False)
    @patch(
        "xupon.adapters.auth.google.credentials.Path.read_text",
        return_value="6.6.87.2-microsoft-standard-WSL2",
    )
    def test_wsl_without_local_adc_does_not_probe_gce_metadata(
        self, _read: Mock, _exists: Mock, loader: Mock
    ) -> None:
        """Given a Google credential resolver,
        When WSL has no local application credentials,
        Then the resolver avoids probing compute metadata.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L18-L21
        """
        with self.assertRaises(DefaultCredentialsError):
            _load_adc(scopes=["scope"])
        loader.assert_not_called()

    def create(self, **kwargs):
        kwargs.setdefault(
            "adc_loader", Mock(side_effect=DefaultCredentialsError("not configured"))
        )
        auth = GoogleAuth(**kwargs)
        self.addCleanup(auth.close)
        return auth

    def test_existing_cli_login_is_cached_with_expiry_across_threads(self) -> None:
        """Given a Google credential resolver,
        When several threads use an existing CLI login,
        Then they share the token until refresh is due.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L29-L40
        """
        loader = Mock(return_value=("private-token", time.time() + 3600))
        auth = self.create(cli_loader=loader)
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
        self.assertEqual(auth.source, "gcloud")
        loader.assert_called_once()

    def test_adc_is_preferred_and_failure_does_not_switch_identity(self) -> None:
        """Given a Google credential resolver,
        When explicit application credentials fail,
        Then authentication fails under the selected identity.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L42-L54
        """
        credentials = Mock(
            token="adc-token",
            expiry=datetime.fromtimestamp(time.time() + 3600, timezone.utc),
        )
        loader = Mock()
        auth = self.create(
            adc_loader=Mock(return_value=(credentials, "project")), cli_loader=loader
        )
        self.assertEqual(auth.access_token(), "adc-token")
        credentials.refresh.assert_called_once()
        self.assertEqual(auth.source, "adc")
        loader.assert_not_called()
        bad = self.create(
            adc_loader=Mock(
                return_value=(
                    Mock(refresh=Mock(side_effect=RuntimeError("private-token"))),
                    "p",
                )
            ),
            cli_loader=loader,
        )
        with self.assertRaises(CloudAuthError) as error:
            bad.access_token()
        self.assertNotIn("private-token", str(error.exception))
        loader.assert_not_called()

    def test_valid_cached_token_is_not_blocked_by_background_refresh(self) -> None:
        """Given a Google credential resolver,
        When a background refresh is pending,
        Then a still-valid cached token remains available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_cloud_auth.py#L56-L75
        """
        refreshing, release = threading.Event(), threading.Event()
        calls = 0

        def load():
            nonlocal calls
            calls += 1
            if calls == 1:
                return "current-token", time.time() + 30
            refreshing.set()
            release.wait(2)
            return "new-token", time.time() + 3600

        auth = self.create(cli_loader=load)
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
            auth = self.create(cli_loader=lambda: (value, expiry))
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

        def load():
            started.set()
            release.wait(2)
            return "cached-token", time.time() + 3600

        auth = GoogleAuth(
            adc_loader=Mock(side_effect=DefaultCredentialsError()), cli_loader=load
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
