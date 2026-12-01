"""Exercise Groq's final transcription contract with synthetic PCM and HTTP."""

import io
import os
import queue
import unittest
import wave
from email import policy
from email.parser import BytesParser
from unittest.mock import patch

import httpx

from xupon.adapters.stt.groq.recognizer import GroqSpeech
from xupon.bootstrap.regional import message
from xupon.voice_interaction.speech_input.cascade import RecognitionCascade
from xupon.voice_interaction.speech_input.ports import RecognitionEvent


class GroqSpeechTests(unittest.TestCase):
    def test_groq_uploads_one_wave_after_finish(self) -> None:
        """Given two blocks of Portuguese command audio,
        When capture ends,
        Then Groq receives one WAV with the configured language and returns final text.

        Source: docs/engineering/providers.md#groq-whisper-large-v3
        """
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"text": " Olá, Xupon! "})

        with patch.dict(os.environ, GROQ_API_KEY="synthetic-key"):
            api = GroqSpeech("pt", transport=httpx.MockTransport(respond))
            self.addCleanup(api.close)
            events: queue.Queue[RecognitionEvent] = queue.Queue()
            stream = api.open_stream(events.put)
            stream.send(b"\x02\x00")
            stream.send(b"\x07\x00")
            self.assertFalse(requests)
            self.assertFalse(api.provides_partials)
            stream.finish()
            stream.finish()
            self.assertEqual(
                events.get(timeout=2), {"kind": "done", "text": "Olá, Xupon!"}
            )
        (request,) = requests
        self.assertEqual(
            str(request.url), "https://api.groq.com/openai/v1/audio/transcriptions"
        )
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["Authorization"], "Bearer synthetic-key")
        envelope = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: "
            + request.headers["content-type"].encode()
            + b"\r\n\r\n"
            + request.content
        )
        parts = {
            part.get_param("name", header="Content-Disposition"): part
            for part in envelope.iter_parts()
        }
        self.assertEqual(parts["model"].get_content(), "whisper-large-v3")
        self.assertEqual(parts["language"].get_content(), "pt")
        self.assertEqual(parts["response_format"].get_content(), "json")
        self.assertEqual(parts["file"].get_content_type(), "audio/wav")
        with wave.open(io.BytesIO(parts["file"].get_content())) as audio:
            self.assertEqual(
                (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()),
                (1, 2, 16000),
            )
            self.assertEqual(audio.readframes(2), b"\x02\x00\x07\x00")

    def test_groq_preserves_sanitized_errors(self) -> None:
        """Given a rejected token, quota, or malformed success body,
        When Groq answers,
        Then the callback retains safe HTTP evidence for the failed attempt.

        Source: docs/engineering/providers.md#groq-whisper-large-v3
        """
        for status, body, key in (
            (401, {"error": "invalid synthetic-key"}, "groq.auth"),
            (429, {"error": "limit"}, "groq.rate_limited"),
            (200, {"unexpected": "reply"}, "groq.unavailable"),
        ):
            with (
                self.subTest(status=status),
                patch.dict(os.environ, GROQ_API_KEY="synthetic-key"),
            ):
                transport = httpx.MockTransport(
                    lambda _: httpx.Response(status, json=body)
                )
                api = GroqSpeech("en", transport=transport)
                self.addCleanup(api.close)
                events: queue.Queue[RecognitionEvent] = queue.Queue()
                stream = api.open_stream(events.put)
                stream.send(b"\x01\x00")
                stream.finish()
                event = events.get(timeout=2)
                self.assertEqual(event["kind"], "error")
                self.assertEqual(event["message"], message(key))
                self.assertEqual(event["diagnostic"]["http_status"], status)
                self.assertEqual(
                    event["diagnostic"]["body"],
                    {"error": "invalid [REDACTED]"} if status == 401 else body,
                )

    def test_groq_reports_missing_key_without_uploading(self) -> None:
        """Given a household without a Groq key,
        When a command is committed,
        Then the attempt reports a credential error locally.

        Source: docs/engineering/providers.md#groq-whisper-large-v3
        """
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock

        from xupon.storage import configuration

        handler = Mock()
        with (
            TemporaryDirectory() as directory,
            patch.dict(os.environ, GROQ_API_KEY=""),
            patch.object(
                configuration, "GROQ_API_KEY_FILE", Path(directory) / "missing"
            ),
        ):
            api = GroqSpeech("pt", transport=httpx.MockTransport(handler))
            self.addCleanup(api.close)
            events: queue.Queue[RecognitionEvent] = queue.Queue()
            stream = api.open_stream(events.put)
            stream.send(b"\x01\x00")
            stream.finish()
            self.assertEqual(
                events.get(timeout=2),
                {
                    "kind": "error",
                    "message": message("groq.auth"),
                    "diagnostic": {"reason": "missing_key"},
                },
            )
            handler.assert_not_called()

    def test_groq_replays_a_failed_upload_to_next_provider(self) -> None:
        """Given a Groq quota error after the utterance ends,
        When the cascade switches to its backup,
        Then it transcribes the same buffered PCM.

        Source: docs/engineering/providers.md#provider-cascades
        """
        from xupon.adapters.stt.uncloseai.recognizer import UncloseSpeech

        captured: list[bytearray] = []

        def reserve(pcm: bytearray) -> str:
            captured.append(pcm)
            return "reserva"

        with patch.dict(os.environ, GROQ_API_KEY="synthetic-key"):
            transport = httpx.MockTransport(lambda _: httpx.Response(429, text="quota"))
            chain = RecognitionCascade(
                {
                    "groq": lambda: GroqSpeech("pt", transport=transport),
                    "uncloseai": lambda: UncloseSpeech(reserve),
                },
                True,
            )
            self.addCleanup(chain.close)
            self.assertFalse(chain.provides_partials)
            events: queue.Queue[RecognitionEvent] = queue.Queue()
            stream = chain.open_stream(events.put)
            stream.send(b"\x01\x00")
            stream.finish()
            self.assertEqual(
                events.get(timeout=2), {"kind": "retrying", "provides_partials": False}
            )
            self.assertEqual(events.get(timeout=2), {"kind": "done", "text": "reserva"})
            self.assertEqual(captured, [b"\x01\x00"])
