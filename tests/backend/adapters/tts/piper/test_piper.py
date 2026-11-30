"""Verify Piper's local transport, PCM format and cancellation without a model."""

import asyncio
import io
import json
import os
import unittest
import wave
from collections.abc import AsyncGenerator
from contextlib import aclosing
from functools import partial
from threading import Event
from unittest.mock import patch

import httpx

from xupon.adapters.tts.piper.voice import PiperVoice
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError


def wav_at_native_rate() -> bytes:
    """Build a short synthetic PCM16 WAV at the Cadu model's native rate."""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x20\x00\xe0" * 1102 + b"\x00\x00")
    return output.getvalue()


class PiperTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_error_body_survives_both_response_streams(self) -> None:
        """Given Piper rejects synthesis with a streamed JSON error,
        When streaming and legacy synthesis call the adapter,
        Then both diagnostic records contain the exact error and HTTP status.

        Source: docs/engineering/providers.md#provider-failure-diagnostics
        """
        body = {"error": "Voice model could not be loaded"}
        statuses = (500, 500, 200, 200)
        pending = iter(statuses)
        transport = httpx.MockTransport(
            lambda _: httpx.Response(
                next(pending),
                headers={"Content-Type": "application/json"},
                stream=httpx.ByteStream(json.dumps(body).encode()),
            )
        )

        async def source() -> AsyncGenerator[str, None]:
            """Ask Piper to synthesize one synthetic sentence."""
            yield "Teste."

        with (
            patch("httpx.Client", partial(httpx.Client, transport=transport)),
            patch("httpx.AsyncClient", partial(httpx.AsyncClient, transport=transport)),
            patch("xupon.storage.telemetry.active", return_value=object()),
            patch("xupon.storage.telemetry.record_provider") as recorded,
        ):
            voice = PiperVoice()
            for _ in range(2):
                with self.assertRaises(VoiceError):
                    voice.synthesize("Teste.", Event())
                with self.assertRaises(VoiceError), provider_attempt("piper", "tts"):
                    async with aclosing(voice.stream(source())) as audio:
                        await anext(audio)
        for status, call in zip(statuses, recorded.call_args_list, strict=True):
            self.assertEqual(
                call.kwargs["diagnostics"]["response"],
                {
                    "reason": "http_error" if status == 500 else "provider_error",
                    "http_status": status,
                    "body": body,
                },
            )

    def test_transport_failure_keeps_the_available_reason(self) -> None:
        """Given a connection refused before Piper can send an HTTP response,
        When legacy synthesis fails,
        Then the diagnostic contains the transport reason and the local error message.

        Source: docs/engineering/providers.md#provider-failure-diagnostics
        """

        def refuse(request: httpx.Request) -> httpx.Response:
            """Simulate the local server refusing the connection."""
            raise httpx.ConnectError("Connection refused", request=request)

        with (
            patch(
                "httpx.Client",
                partial(httpx.Client, transport=httpx.MockTransport(refuse)),
            ),
            patch("xupon.storage.telemetry.active", return_value=object()),
            patch("xupon.storage.telemetry.record_provider") as recorded,
            self.assertRaises(VoiceError),
        ):
            PiperVoice().synthesize("Teste.", Event())
        details = recorded.call_args.kwargs["diagnostics"]
        self.assertEqual(
            details["response"],
            {
                "reason": "connection_error",
                "transport_error": "ConnectError",
                "transport_message": "Connection refused",
            },
        )
        self.assertTrue(details["local_error"])

    async def test_stream_starts_early_and_waits_for_consumer(self) -> None:
        """Given fragmented reply text with a performance direction and multiple sentences,
        When the stream receives its first complete sentence,
        Then it emits 24 kHz PCM and closing it prevents any work beyond that sentence.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        requests = []

        def synthesize(request: httpx.Request) -> httpx.Response:
            """Record the loopback JSON request and return a native-rate WAV."""
            requests.append((str(request.url), json.loads(request.content)))
            return httpx.Response(200, content=wav_at_native_rate())

        async def fragments() -> AsyncGenerator[str, None]:
            """Leave an additional sentence buffered and keep the upstream writer open."""
            yield "[short"
            yield " pause] Olá. Segunda frase! Terceira"
            self.fail("Piper read ahead while the playback consumer was paused")

        transport = httpx.MockTransport(synthesize)
        with (
            patch.dict(os.environ, {"XUPON_PIPER_PORT": "5052"}),
            patch("httpx.AsyncClient", partial(httpx.AsyncClient, transport=transport)),
        ):
            async with aclosing(PiperVoice().stream(fragments())) as stream:
                pcm = await anext(stream)
                self.assertEqual(len(pcm), 4800)
        self.assertEqual(
            requests, [("http://127.0.0.1:5052/synthesize", {"text": "Olá."})]
        )

    async def test_stream_interrupt_cancels_in_flight_request(self) -> None:
        """Given a Piper request waiting for audio and another sentence in the same turn,
        When the playback task is interrupted,
        Then the current HTTP request is cancelled and the next sentence is never sent.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        started, closed = asyncio.Event(), asyncio.Event()
        requests = []

        async def synthesize(request: httpx.Request) -> httpx.Response:
            """Block the local response until the streaming task is interrupted."""
            requests.append(json.loads(request.content)["text"])
            started.set()
            try:
                await asyncio.Future()
                self.fail("The request was expected to be cancelled")
            finally:
                closed.set()

        async def fragments() -> AsyncGenerator[str, None]:
            """Offer two sentences in one input delta."""
            yield "Primeira frase. Outra frase."

        transport = httpx.MockTransport(synthesize)
        with patch(
            "httpx.AsyncClient", partial(httpx.AsyncClient, transport=transport)
        ):
            async with aclosing(PiperVoice().stream(fragments())) as stream:
                read = asyncio.create_task(anext(stream))
                try:
                    await asyncio.wait_for(started.wait(), 1)
                finally:
                    read.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await read
        self.assertTrue(closed.is_set())
        self.assertEqual(requests, ["Primeira frase."])

    def test_legacy_outputs_normalized_wav(self) -> None:
        """Given two sentences and a performance direction in a legacy reply,
        When Piper returns native-rate mono WAV segments,
        Then the adapter sends only speakable text and returns one 24 kHz WAV.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        requests = []

        def synthesize(request: httpx.Request) -> httpx.Response:
            """Return a valid WAV for each requested sentence."""
            requests.append(json.loads(request.content)["text"])
            return httpx.Response(200, content=wav_at_native_rate())

        transport = httpx.MockTransport(synthesize)
        with patch("httpx.Client", partial(httpx.Client, transport=transport)):
            audio = PiperVoice().synthesize("[sussurro] Olá. Até logo!", Event())
        self.assertEqual(requests, ["Olá.", "Até logo!"])
        with wave.open(io.BytesIO(audio)) as wav:
            self.assertEqual(wav.getparams()[:4], (1, 2, 24000, 4800))

    def test_legacy_discards_interrupted_audio(self) -> None:
        """Given a legacy turn interrupted while Piper handles its first sentence,
        When the server returns that sentence's audio,
        Then the adapter raises cancellation and skips the rest of the reply.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        cancelled = Event()
        requests = []

        def synthesize(request: httpx.Request) -> httpx.Response:
            """Cancel the turn before the client receives audio."""
            requests.append(json.loads(request.content)["text"])
            cancelled.set()
            return httpx.Response(200, content=wav_at_native_rate())

        transport = httpx.MockTransport(synthesize)
        with patch("httpx.Client", partial(httpx.Client, transport=transport)):
            with self.assertRaises(Cancelled):
                PiperVoice().synthesize("Primeira frase. Outra frase.", cancelled)
        self.assertEqual(requests, ["Primeira frase."])

    def test_legacy_rejects_truncated_wav(self) -> None:
        """Given a successful HTTP response containing a truncated WAV,
        When the adapter decodes the audio,
        Then it raises a voice error before any WAV reaches playback.

        Source: docs/engineering/providers.md#local-piper-synthesis
        """
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, content=wav_at_native_rate()[:-2])
        )
        with patch("httpx.Client", partial(httpx.Client, transport=transport)):
            with self.assertRaises(VoiceError):
                PiperVoice().synthesize("Olá.", Event())
