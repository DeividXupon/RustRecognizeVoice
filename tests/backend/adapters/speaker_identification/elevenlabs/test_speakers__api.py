"""Behavior tests for speakers."""

import io
import json
import threading
import unittest
from unittest.mock import patch
import wave
import requests
from xupon.adapters.speaker_identification.elevenlabs.identifier import (
    MAX_PCM_BYTES,
    TRANSCRIBE_URL,
    SpeakerCancelled,
    SpeakerIdentifier,
    result,
)
from tests.support.speakers import PCM, CONFIG, transcript, response


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.auth = patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.load_api_key",
            return_value="private-key",
        ).start()
        self.config = patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.credential_location",
            return_value={},
        ).start()
        self.get = patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.requests.get"
        ).start()
        self.post = patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.requests.post"
        ).start()
        self.addCleanup(patch.stopall)
        self.api = SpeakerIdentifier(config_loader=lambda: CONFIG)

    def test_posts_original_pcm_in_mono_16khz_wav_with_library_enabled(self) -> None:
        """Given a synthetic speaker-identification request,
        When original mono 16 kHz PCM is submitted,
        Then the WAV preserves it and enables the speaker library.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L94-L111
        """
        response(self.post)
        self.assertEqual(self.api.identify(PCM), result("known", "locutor-teste"))
        args = self.post.call_args
        self.assertEqual(args.args, (TRANSCRIBE_URL,))
        self.assertEqual(args.kwargs["headers"], {"xi-api-key": "private-key"})
        self.assertEqual(args.kwargs["data"]["diarize"], "true")
        self.assertEqual(args.kwargs["data"]["use_speaker_library"], "true")
        self.assertEqual(args.kwargs["data"]["model_id"], "scribe_v2")
        self.assertEqual(args.kwargs["data"]["language_code"], "pt")
        self.assertFalse(args.kwargs["allow_redirects"])
        self.assertTrue(args.kwargs["stream"])
        self.assertEqual(args.kwargs["timeout"], (5, 20))
        with wave.open(io.BytesIO(args.kwargs["files"]["file"][1]), "rb") as reader:
            self.assertEqual(
                (reader.getnchannels(), reader.getsampwidth(), reader.getframerate()),
                (1, 2, 16000),
            )
            self.assertEqual(reader.readframes(reader.getnframes()), PCM)
        self.get.assert_not_called()
        self.post.assert_called_once()

    def test_silent_short_invalid_disabled_audio_never_authenticates_or_bills(
        self,
    ) -> None:
        """Given a synthetic speaker-identification request,
        When audio is silent, short, invalid or identification is disabled,
        Then no authenticated or billable request occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L113-L122
        """
        for pcm in (b"", b"\x00\x00" * 16000, b"\x01\x00" * 100):
            self.assertEqual(self.api.identify(pcm)["phase"], "idle")
        for pcm in (b"\x01", PCM * (MAX_PCM_BYTES // len(PCM) + 1), "not-pcm"):
            self.assertEqual(self.api.identify(pcm)["phase"], "error")
        self.api.config_loader = lambda: {**CONFIG, "enabled": False}
        self.assertEqual(self.api.identify(PCM)["phase"], "idle")
        self.auth.assert_not_called()
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_api_errors_are_not_unknown_and_never_print_payload_or_retry(self) -> None:
        """Given a synthetic speaker-identification request,
        When the API rejects the request,
        Then the result stays display-safe while the failed call preserves its diagnostic body.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L124-L139
        """
        for status in (302, 400, 401, 402, 403, 404, 422, 429, 500):
            with self.subTest(status=status):
                self.post.reset_mock()
                http = response(
                    self.post,
                    {"detail": "Speaker error", "secret": "private-key"},
                    status,
                )
                with (
                    patch("xupon.storage.telemetry.active", return_value=object()),
                    patch("xupon.storage.telemetry.record_provider") as recorded,
                ):
                    value = self.api.identify(PCM)
                self.assertEqual(recorded.call_args.args[5], "error")
                self.assertEqual(
                    recorded.call_args.kwargs["diagnostics"]["response"],
                    {
                        "reason": "http_error",
                        "http_status": status,
                        "body": {"detail": "Speaker error", "secret": "[REDACTED]"},
                    },
                )
                self.assertEqual(value["phase"], "error")
                self.assertNotIn("private-key", str(value))
                self.assertEqual(value["speaker_id"], "")
                http.iter_content.assert_called_once()
                self.post.assert_called_once()
        for error in (
            requests.Timeout("private-key"),
            requests.ConnectionError("private-key"),
        ):
            self.post.side_effect = error
            value = self.api.identify(PCM)
            self.assertEqual(value["phase"], "error")
            self.assertNotIn("private-key", str(value))

    def test_invalid_and_oversized_response_do_not_become_unknown(self) -> None:
        """Given a synthetic speaker-identification request,
        When the response is invalid or oversized,
        Then it reports an error instead of unknown identity.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L141-L150
        """
        http = response(self.post)
        for body in (b"not-json private-key", b"[]", b"{}"):
            http.iter_content.return_value = [body]
            value = self.api.identify(PCM)
            self.assertEqual(value["phase"], "error")
            self.assertNotIn("private-key", str(value))
        http.iter_content.return_value = [b"{}", b"{}"]
        with patch(
            "xupon.adapters.speaker_identification.elevenlabs.identifier.MAX_RESPONSE_BYTES",
            3,
        ):
            self.assertEqual(self.api.identify(PCM)["phase"], "error")

    def test_no_configured_ids_never_authenticates_or_transcribes(self) -> None:
        """Given a synthetic speaker-identification request,
        When the profile has no registered IDs,
        Then no authentication or transcription is attempted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L152-L157
        """
        self.api = SpeakerIdentifier(
            config_loader=lambda: {**CONFIG, "speaker_ids": []}
        )
        self.assertEqual(self.api.identify(PCM)["phase"], "error")
        self.auth.assert_not_called()
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_cancel_before_auth_and_during_transfer(self) -> None:
        """Given a synthetic speaker-identification request,
        When cancellation happens before auth or during transfer,
        Then the pending request cannot produce a usable result.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L159-L173
        """
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(SpeakerCancelled):
            self.api.identify(PCM, cancelled)
        self.auth.assert_not_called()
        cancelled.clear()
        http = response(self.post)

        def chunks(**_kwargs):
            cancelled.set()
            yield json.dumps(transcript("locutor-teste")).encode()

        http.iter_content.side_effect = chunks
        with self.assertRaises(SpeakerCancelled):
            self.api.identify(PCM, cancelled)
        self.post.return_value.__exit__.assert_called_once()
