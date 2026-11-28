"""Behavior tests for streaming."""

import asyncio
import base64
import json
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response
from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.adapters.tts.elevenlabs.voice import load_voice_config
from tests.support.streams import fragments, BytesStream, FakeSocket


class ElevenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.key = patch(
            "xupon.adapters.tts.elevenlabs.streaming.load_api_key",
            return_value="private-key",
        )
        self.key.start()
        self.addCleanup(self.key.stop)

    async def test_dialogue_alignment_marks_mid_reply_eye_change_in_playback_seconds(
        self,
    ) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When aligned dialogue changes expression midway,
        Then the eye change is timed in seconds of actual playback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L142-L157
        """
        from xupon.voice_interaction.speech_output.reactions import ExpressionTrack

        socket = FakeSocket()
        socket.sent_audio = True
        audio = base64.b64encode(
            bytes(24000)
        ).decode()  # Each packet contains half a second of audio.
        for token, ms in [("[sad]Oi", 0), ("[happy]sim", 150)]:
            await socket.incoming.put(
                json.dumps(
                    {
                        "audio": audio,
                        "alignment": {"chars": [token], "char_start_times_ms": [ms]},
                    }
                )
            )
        connector = AsyncMock(return_value=socket)
        provider = ElevenStreamingVoice(ws_connect=connector)
        self.addAsyncCleanup(provider.aclose)
        track = ExpressionTrack("[sad]Oi[happy]sim")
        chunks = [
            c
            async for c in provider.stream(
                fragments(["[sad]Oi[happy]sim"]), expressions=track
            )
        ]
        self.assertEqual(sum(map(len, chunks)), 48000)
        self.assertIn("sync_alignment=true", connector.call_args.args[0])
        self.assertEqual(
            [track.at(t) for t in (0, 0.60, 0.66)], ["sad", "sad", "happy"]
        )

    async def test_v4_dialogue_keeps_voice_native_tags_and_even_pcm_without_waiting_for_text_end(
        self,
    ) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When v4 dialogue receives incremental text,
        Then voice, tags and even-length PCM are preserved before text completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L159-L188
        """
        socket = FakeSocket(early=True)
        connector = AsyncMock(return_value=socket)
        provider = ElevenStreamingVoice(ws_connect=connector)
        gate = asyncio.Event()

        async def text():
            yield "[proud, grandiose, projecting with rising emphasis]"
            yield " Minha genialidade "
            await gate.wait()
            yield "está pronta."

        generator = provider.stream(text())
        try:
            self.assertEqual(await asyncio.wait_for(anext(generator), 1), b"\x01\x00")
            self.assertFalse(gate.is_set())
            gate.set()
            rest = [chunk async for chunk in generator]
            self.assertEqual(b"".join(rest), b"\x02\x00")
            url = connector.call_args.args[0]
            self.assertIn("/text-to-dialogue/stream-input?", url)
            self.assertIn("model_id=eleven_v4", url)
            self.assertIn("output_format=pcm_24000", url)
            self.assertEqual(
                socket.sent[0]["voices"], [load_voice_config()["voice_id"]]
            )
            sent_text = [
                entry["text"]
                for data in socket.sent
                for entry in data.get("inputs", [])
            ]
            self.assertTrue(
                all(value.count("[") == value.count("]") for value in sent_text)
            )
            self.assertEqual(
                "".join(sent_text).count(load_voice_config()["base_direction"]), 1
            )
            self.assertTrue(socket.closed)
        finally:
            gate.set()
            await generator.aclose()
            await provider.aclose()

    async def test_cancel_closes_transport_and_never_flushes_pending_text(self) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When synthesis is cancelled,
        Then the transport closes without flushing queued text.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L190-L214
        """
        socket = FakeSocket(early=True)
        provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket))
        input_closed = asyncio.Event()

        async def text():
            try:
                yield "Esta frase está sendo falada. "
                await asyncio.Event().wait()
            finally:
                input_closed.set()

        generator = provider.stream(text())
        try:
            await anext(generator)
            await anext(generator)
            task = asyncio.create_task(anext(generator))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(socket.closed)
            self.assertTrue(input_closed.is_set())
            self.assertFalse(
                any(
                    data.get("flush") or data.get("close_socket")
                    for data in socket.sent
                )
            )
        finally:
            await generator.aclose()
            await provider.aclose()

    async def test_consumer_aclose_at_yield_releases_websocket_and_source(self) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When the consumer closes while audio is yielded,
        Then both socket and text source are released.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L216-L227
        """
        socket = FakeSocket(early=True)
        provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket))

        async def text():
            yield "Texto parcial. "
            await asyncio.Event().wait()

        generator = provider.stream(text())
        await anext(generator)
        await generator.aclose()
        self.assertTrue(socket.closed)
        self.assertFalse(any(data.get("close_socket") for data in socket.sent))
        await provider.aclose()

    async def test_unsupported_handshake_falls_back_to_http_sentences_same_voice_and_stitching(
        self,
    ) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When the dialogue handshake is unsupported,
        Then sentence-level HTTP uses the same voice and stitches the segments.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L229-L243
        """
        connector = AsyncMock(
            side_effect=InvalidStatus(
                Response(404, "Not found", Headers(), b"private-error")
            )
        )
        calls = []

        async def handler(request):
            calls.append(request)
            return httpx.Response(
                200,
                headers={"request-id": f"request-{len(calls)}"},
                stream=BytesStream([b"\x01", b"\x00"]),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ElevenStreamingVoice(ws_connect=connector, client=client)
            audio = b"".join(
                [
                    chunk
                    async for chunk in provider.stream(
                        fragments(["Primeira frase. ", "Segunda frase."])
                    )
                ]
            )
        self.assertEqual(audio, b"\x01\x00" * 2)
        self.assertEqual(provider.transport_used, "http")
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            json.loads(calls[1].content)["previous_request_ids"], ["request-1"]
        )
        self.assertTrue(
            all(json.loads(call.content)["model_id"] == "eleven_v4" for call in calls)
        )
        self.assertTrue(
            all(
                "/text-to-speech/" + load_voice_config()["voice_id"] + "/stream"
                in str(call.url)
                for call in calls
            )
        )

    async def test_no_fallback_or_retry_after_any_audio(self) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When the stream fails after any audio has arrived,
        Then neither fallback nor a replay is attempted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L245-L257
        """
        socket = FakeSocket(early=True, fail_after_audio=True)
        calls = []
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: calls.append(request))
        ) as client:
            provider = ElevenStreamingVoice(
                ws_connect=AsyncMock(return_value=socket), client=client
            )
            generator = provider.stream(fragments(["Texto completo. "]))
            await anext(generator)
            await anext(generator)
            with self.assertRaises(VoiceError) as error:
                await anext(generator)
            self.assertNotIn("private detail", str(error.exception))
        self.assertFalse(calls)
        self.assertTrue(socket.closed)

    async def test_numeric_text_rejected_by_ttd_uses_http_once_without_changing_words(
        self,
    ) -> None:
        """Given a streaming ElevenLabs synthesizer,
        When dialogue rejects numeric text,
        Then one HTTP fallback preserves the exact words.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming.py#L259-L278
        """
        socket = FakeSocket()

        async def reject_numeric(message):
            data = json.loads(message)
            socket.sent.append(data)
            if data.get("inputs"):
                await socket.incoming.put(
                    json.dumps(
                        {
                            "code": 1008,
                            "error": "input_text_empty",
                            "message": "private detail",
                        }
                    )
                )

        socket.send = reject_numeric
        calls = []

        async def handler(request):
            calls.append(request)
            return httpx.Response(200, stream=BytesStream([b"\x01\x00"]))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ElevenStreamingVoice(
                ws_connect=AsyncMock(return_value=socket), client=client
            )
            audio = [item async for item in provider.stream(fragments(["5."]))]
        self.assertEqual(audio, [b"\x01\x00"])
        self.assertEqual(len(calls), 1)
        self.assertTrue(json.loads(calls[0].content)["text"].endswith("5."))
        self.assertEqual(provider.transport_used, "http")
        self.assertIn("resposta curta", provider.fallback_reason)
