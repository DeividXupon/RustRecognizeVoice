"""Exercise the OpenAI transcription model's multipart language and callback contracts."""

import queue
import unittest
from unittest.mock import patch

import httpx

from xupon.adapters.stt.openai.recognizer import OpenAISpeech


class OpenAITranscriptionTests(unittest.TestCase):
    def test_openai_transcription_uses_model_language_hints(self):
        """Given a synthetic utterance and either supported transcription family,
        When capture commits its PCM,
        Then the selected model receives a WAV and its supported language hint and returns a final transcript.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        for model, field in (
            ("gpt-transcribe", "languages[]"),
            ("gpt-4o-mini-transcribe", "language"),
        ):
            with self.subTest(model=model):
                requests = []

                def respond(request):
                    requests.append(request)
                    return httpx.Response(200, json={"text": "Olá"})

                speech = OpenAISpeech(
                    "pt", model=model, transport=httpx.MockTransport(respond)
                )
                self.addCleanup(speech.close)
                results = queue.Queue()
                stream = speech.open_stream(results.put)
                stream.send(bytes(8))
                self.assertEqual(requests, [])
                stream.finish()
                self.assertEqual(
                    results.get(timeout=2), {"kind": "done", "text": "Olá"}
                )
                (request,) = requests
                self.assertEqual(request.url.path, "/v1/audio/transcriptions")
                self.assertEqual(request.headers["authorization"], "Bearer fixture-key")
                self.assertIn(f'name="{field}"\r\n\r\npt\r\n'.encode(), request.content)
                self.assertIn(model.encode(), request.content)
                self.assertIn(b"RIFF", request.content)
