import asyncio
from datetime import datetime, timezone
import threading
import time
import unittest
from unittest.mock import Mock, patch

from google.auth.exceptions import DefaultCredentialsError

from xupon.adapters.auth.google.credentials import CloudAuthError, GoogleAuth, SharedGoogleCredentials, _load_adc


class AuthTests(unittest.TestCase):
    @patch.dict('os.environ', {}, clear=True)
    @patch('xupon.adapters.auth.google.credentials.google.auth.default')
    @patch('xupon.adapters.auth.google.credentials.Path.is_file', return_value=False)
    @patch('xupon.adapters.auth.google.credentials.Path.read_text', return_value='6.6.87.2-microsoft-standard-WSL2')
    def test_wsl_without_local_adc_does_not_probe_gce_metadata(self, _read, _exists, loader):
        with self.assertRaises(DefaultCredentialsError):
            _load_adc(scopes=['scope'])
        loader.assert_not_called()

    def create(self, **kwargs):
        kwargs.setdefault("adc_loader", Mock(side_effect=DefaultCredentialsError("not configured")))
        auth = GoogleAuth(**kwargs)
        self.addCleanup(auth.close)
        return auth

    def test_existing_cli_login_is_cached_with_expiry_across_threads(self):
        loader = Mock(return_value=("private-token", time.time() + 3600))
        auth = self.create(cli_loader=loader)
        outputs = []
        threads = [threading.Thread(target=lambda: outputs.append(auth.access_token())) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(1)
        self.assertEqual(outputs, ["private-token"] * 10)
        self.assertEqual(auth.source, "gcloud")
        loader.assert_called_once()

    def test_adc_is_preferred_and_failure_does_not_switch_identity(self):
        credentials = Mock(token="adc-token", expiry=datetime.fromtimestamp(time.time() + 3600, timezone.utc))
        loader = Mock()
        auth = self.create(adc_loader=Mock(return_value=(credentials, "project")), cli_loader=loader)
        self.assertEqual(auth.access_token(), "adc-token")
        credentials.refresh.assert_called_once()
        self.assertEqual(auth.source, "adc")
        loader.assert_not_called()
        bad = self.create(adc_loader=Mock(return_value=(Mock(refresh=Mock(side_effect=RuntimeError("private-token"))), "p")), cli_loader=loader)
        with self.assertRaises(CloudAuthError) as error:
            bad.access_token()
        self.assertNotIn("private-token", str(error.exception))
        loader.assert_not_called()

    def test_valid_cached_token_is_not_blocked_by_background_refresh(self):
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
            self.assertLess(time.monotonic() - start, .1)
        finally:
            release.set()

    def test_expired_or_invalid_tokens_are_rejected_without_exposing_values(self):
        for value, expiry in (("private token", time.time() + 3600), ("secret", time.time() - 1)):
            auth = self.create(cli_loader=lambda: (value, expiry))
            with self.assertRaises(CloudAuthError) as error:
                auth.access_token()
            self.assertNotIn(value, str(error.exception))

    def test_grpc_credentials_use_current_cache_and_keep_quota_project(self):
        auth = Mock(access_token=Mock(side_effect=["initial-token", "rotated-token"]))
        credentials = SharedGoogleCredentials(auth, "xupon-project")
        headers = {}
        credentials.before_request(None, "POST", "https://speech.googleapis.com", headers)
        self.assertEqual(headers["authorization"], "Bearer rotated-token")
        self.assertEqual(headers["x-goog-user-project"], "xupon-project")

    @patch("xupon.adapters.auth.google.credentials.get_google_auth")
    @patch("google.cloud.speech_v1.SpeechClient")
    def test_smart_speech_reuses_client_until_explicit_shutdown(self, client, auth):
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
    async def test_async_token_uses_cache_and_cancellation_does_not_break_shared_refresh(self):
        started, release = threading.Event(), threading.Event()
        def load():
            started.set()
            release.wait(2)
            return "cached-token", time.time() + 3600
        auth = GoogleAuth(adc_loader=Mock(side_effect=DefaultCredentialsError()), cli_loader=load)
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


if __name__ == "__main__":
    unittest.main()
