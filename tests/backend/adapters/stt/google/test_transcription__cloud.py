"""Behavior tests for transcription."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from xupon.adapters.stt.google.recognizer import (
    GoogleSpeech,
    SpeechStream,
    Transcript,
    cloud_error,
)


class CloudTests(unittest.TestCase):
    @patch(
        "xupon.adapters.auth.google.credentials.GoogleAuth.access_token",
        side_effect=["startup-token", "first-token", "renewed-token"],
    )
    @patch("google.cloud.speech_v1.SpeechClient")
    def test_each_session_obtains_current_credentials_without_assuming_token_lifetime(
        self, client: Mock, auth: Mock
    ) -> None:
        """Given a Google recognition stream,
        When a new session is opened,
        Then it obtains current credentials independently of assumed token lifetime.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L530-L536
        """
        api = GoogleSpeech("xupon-test-project")
        api.client()
        api.client()
        credentials = [call.kwargs["credentials"] for call in client.call_args_list]
        self.assertEqual(
            [credential.token for credential in credentials],
            ["first-token", "renewed-token"],
        )
        self.assertTrue(all(c.quota_project_id == api.project for c in credentials))

    @patch(
        "xupon.adapters.auth.google.credentials.GoogleAuth.access_token",
        return_value="test-token",
    )
    def test_config_uses_streaming_events_word_times_and_portuguese(
        self, auth: Mock
    ) -> None:
        """Given a Google recognition stream,
        When the Portuguese profile starts a stream,
        Then the request enables streaming events and word timings in the selected language.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L539-L550
        """
        api = GoogleSpeech("xupon-test-project")
        config = api.config()
        self.assertTrue(config.interim_results)
        self.assertTrue(config.enable_voice_activity_events)
        self.assertTrue(config.config.enable_word_time_offsets)
        self.assertEqual(config.config.sample_rate_hertz, 16000)
        self.assertEqual(config.config.language_code, "pt-BR")
        self.assertEqual(
            config.voice_activity_timeout.speech_end_timeout.total_seconds(), 1.0
        )
        timeout = type(config).pb(config).voice_activity_timeout.speech_end_timeout
        self.assertEqual((timeout.seconds, timeout.nanos), (1, 0))
        self.assertFalse(config.single_utterance)

    def test_final_segments_interim_revisions_and_repeated_words_do_not_duplicate_text(
        self,
    ) -> None:
        """Given a Google recognition stream,
        When interim revisions and final segments contain repeated words,
        Then the assembled transcript avoids duplicating the same result.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L552-L568
        """
        from google.cloud import speech_v1 as speech

        def result(text, seconds, final=False):
            return speech.StreamingRecognitionResult(
                alternatives=[
                    {
                        "transcript": text,
                        "words": [{"word": text, "end_time": {"seconds": seconds}}],
                    }
                ],
                result_end_time={"seconds": seconds},
                is_final=final,
            )

        transcript = Transcript()
        transcript.update([result("Acenda", 1)])
        transcript.update([result("Acenda a luz.", 2, True), result("da", 3)])
        self.assertEqual(transcript.text, "Acenda a luz. da")
        transcript.update(
            [result("Acenda a luz.", 2, True), result("da sala.", 4, True)]
        )
        self.assertEqual(transcript.text, "Acenda a luz. da sala.")
        transcript.update([result("Luz.", 5, True)])
        self.assertEqual(transcript.text, "Acenda a luz. da sala. Luz.")
        self.assertEqual(transcript.word_end_ms, 5000)

    def test_grpc_failures_do_not_expose_credentials(self) -> None:
        """Given a Google recognition stream,
        When gRPC fails during recognition,
        Then credential material stays out of the public error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L570-L574
        """
        from google.api_core import exceptions

        error = cloud_error(exceptions.PermissionDenied("Bearer secret-token"))
        self.assertIn("faturamento", error)
        self.assertNotIn("secret-token", error)

    def test_network_wait_does_not_block_microphone_and_queue_is_bounded(self) -> None:
        """Given a Google recognition stream,
        When the network stalls while PCM arrives,
        Then microphone input remains responsive and buffering stays bounded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L576-L598
        """
        entered, release = threading.Event(), threading.Event()
        api = Mock()

        def slow_client():
            entered.set()
            release.wait(timeout=3)
            return Mock()

        api.client.side_effect = slow_client
        stream = SpeechStream(api, Mock())
        try:
            self.assertTrue(entered.wait(timeout=1))
            for _ in range(50):
                stream.send(bytes(2560))
            with self.assertRaisesRegex(RuntimeError, "conexão"):
                stream.send(bytes(2560))
            stream.cancel()
        finally:
            release.set()
            stream.thread.join(timeout=2)
        self.assertFalse(stream.thread.is_alive())
        api.config.assert_not_called()

    def test_request_iterator_preserves_pcm_and_half_closes_after_draining(
        self,
    ) -> None:
        # Hold the network thread idle while inspecting the gRPC request iterator.
        """Given a Google recognition stream,
        When the stream is finished with queued PCM,
        Then samples drain in order before the request half-closes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L600-L611
        """
        with patch("threading.Thread.start"):
            api = SimpleNamespace(
                speech=SimpleNamespace(StreamingRecognizeRequest=lambda **kw: kw)
            )
            stream = SpeechStream(api, Mock())
        pcm = bytes(range(256)) * 20
        stream.send(pcm)
        stream.finish()
        requests = list(stream._requests())
        self.assertEqual(b"".join(r["audio_content"] for r in requests), pcm)
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(len(r["audio_content"]) <= 2560 for r in requests))
