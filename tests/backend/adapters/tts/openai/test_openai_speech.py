"""Verify both OpenAI speech transports with synthetic audio and no device."""

import base64
import io
import json
import unittest
import wave
from contextlib import aclosing
from threading import Event
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from xupon.bootstrap.openai_providers import voice
from xupon.bootstrap.provider_settings import ProviderSettings
from xupon.storage.provider_details import failure_response
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError


async def sentence():
    """Yield a sentence split across two text deltas."""
    yield "Public "
    yield "sentence."


class OpenAISpeechTests(unittest.IsolatedAsyncioTestCase):
    async def test_realtime_closes_after_interruption_and_redacts_errors(self):
        """Given a synthetic Realtime connection and a short sentence,
        When playback stops after the first sample or the provider rejects the request,
        Then the socket closes and the rejection retains its reason with the key masked.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        service = voice(ProviderSettings())
        manager = MagicMock()
        socket = AsyncMock()
        manager.__aenter__.return_value = socket
        connect = self.enterContext(
            patch("xupon.adapters.tts.openai.realtime.connect", return_value=manager)
        )
        sample = b"\x01\x00"
        socket.recv.side_effect = [
            json.dumps(
                {
                    "type": "response.output_audio.delta",
                    "delta": base64.b64encode(sample).decode(),
                }
            )
        ]
        async with aclosing(service.stream(sentence())) as audio:
            self.assertEqual(await anext(audio), sample)
        manager.__aexit__.assert_awaited_once()
        socket.recv.assert_awaited_once()
        self.assertEqual(
            connect.call_args.kwargs["additional_headers"],
            {"Authorization": "Bearer fixture-key"},
        )
        payload = json.loads(socket.send.await_args.args[0])["response"]
        self.assertEqual(
            payload["input"][0]["content"],
            [{"type": "input_text", "text": "Public sentence."}],
        )
        self.assertEqual(payload["conversation"], "none")
        self.assertEqual(
            payload["audio"]["output"]["format"], {"type": "audio/pcm", "rate": 24000}
        )
        socket.recv.side_effect = [
            json.dumps({"type": "error", "error": {"message": "Rejected fixture-key"}})
        ]
        with self.assertRaises(VoiceError) as failure:
            async for _ in service.stream(sentence()):
                self.fail("unexpected audio")
        self.assertEqual(
            failure_response(failure.exception)["body"]["error"]["message"],
            "Rejected [REDACTED]",
        )
        cancelled = Event()
        cancelled.set()
        with patch("xupon.adapters.tts.openai.realtime.sync_connect") as opening:
            with self.assertRaises(Cancelled):
                service.synthesize("Public sentence.", cancelled)
        opening.assert_not_called()

    async def test_audio_speech_builds_matching_pcm_and_wave(self):
        """Given a Speech API model and a synthetic PCM response,
        When synthesis runs in streaming and batch mode,
        Then both select the configured voice and return the same complete mono 24 kHz samples.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        pcm = b"\x01\x00\x03\x00"

        def respond(request):
            self.assertEqual(request.url.path, "/v1/audio/speech")
            payload = json.loads(request.content)
            self.assertIn("conversationally", payload.pop("instructions"))
            self.assertEqual(
                payload,
                {
                    "input": "Public sentence.",
                    "model": "gpt-4o-mini-tts",
                    "voice": "coral",
                    "response_format": "pcm",
                },
            )
            return httpx.Response(
                200, content=pcm, headers={"Content-Type": "audio/pcm"}
            )

        transport = httpx.MockTransport(respond)
        service = voice(
            ProviderSettings(openai_tts_model="gpt-4o-mini-tts", openai_voice="coral")
        )
        client = httpx.Client(transport=transport)
        with patch("httpx.Client", return_value=client):
            raw = service.synthesize("Public sentence.", Event())
        with wave.open(io.BytesIO(raw)) as wav:
            self.assertEqual(
                (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()),
                (1, 2, 24000),
            )
            self.assertEqual(wav.readframes(wav.getnframes()), pcm)
        client = httpx.AsyncClient(transport=transport)
        with patch("httpx.AsyncClient", return_value=client):
            self.assertEqual(
                b"".join([block async for block in service.stream(sentence())]), pcm
            )

    async def test_encoded_audio_is_rejected_before_playback(self):
        """Given a Speech API request for PCM and a response labeled as MPEG,
        When synthesis starts,
        Then the first read fails before any compressed bytes reach the speaker.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        transport = httpx.MockTransport(
            lambda _: httpx.Response(
                200, content=b"ID3!", headers={"Content-Type": "audio/mpeg"}
            )
        )
        service = voice(ProviderSettings(openai_tts_model="gpt-4o-mini-tts"))
        client = httpx.AsyncClient(transport=transport)
        with patch("httpx.AsyncClient", return_value=client):
            async with aclosing(service.stream(sentence())) as output:
                with self.assertRaises(VoiceError):
                    await anext(output)
