"""TTS real WebSocket framing with a playback consumer slower than synthesis."""

import asyncio
import base64
import json
import struct
import unittest
from unittest.mock import patch

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
from xupon.voice_interaction.speech_output.ports import VoiceError


def pcm(index):
    return struct.pack("<h", index + 1) * 2400


async def complete_text():
    yield "Uma resposta longa para o teste local. "


class StreamingBackpressureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        key = patch(
            "xupon.adapters.tts.elevenlabs.streaming.load_api_key",
            return_value="local-test-only",
        )
        key.start()
        self.addCleanup(key.stop)

    async def provider(
        self,
        audio,
        *,
        final=True,
        close_error=False,
        wait_text_end=True,
        pong_received: asyncio.Event | None = None,
    ):
        server_closed = asyncio.Event()
        connections = []

        async def handler(socket):
            try:
                while True:
                    data = json.loads(await socket.recv())
                    if data.get("close_socket") or (
                        not wait_text_end and data.get("inputs")
                    ):
                        break
                for chunk in audio:
                    await socket.send(
                        json.dumps({"audio": base64.b64encode(chunk).decode()})
                    )
                if pong_received is not None:
                    pong = await socket.ping()
                    await pong
                    pong_received.set()
                if final:
                    await socket.send(json.dumps({"is_final": True}))
                if close_error:
                    await socket.close(code=1011, reason="private-provider-detail")
                await socket.wait_closed()
            except ConnectionClosed:
                pass
            finally:
                server_closed.set()

        # Repeated PCM must fill transport buffers instead of compressing into one read.
        server = await serve(
            handler, "127.0.0.1", 0, ping_interval=None, compression=None
        )

        async def close_server():
            server.close()
            await server.wait_closed()

        self.addAsyncCleanup(close_server)
        port = server.sockets[0].getsockname()[1]

        async def connector(_url, **kwargs):
            socket = await connect(f"ws://127.0.0.1:{port}", **kwargs)
            connections.append(socket)
            return socket

        provider = ElevenStreamingVoice(ws_connect=connector)
        self.addAsyncCleanup(provider.aclose)
        return provider, connections, server_closed

    async def test_long_audio_drains_network_while_playback_consumer_is_paused(
        self,
    ) -> None:
        """Given a streaming transport and a slow playback consumer,
        When playback pauses during long audio,
        Then the network reader continues draining into bounded storage.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming_backpressure.py#L75-L88
        """
        expected = [pcm(index) for index in range(80)]
        pong_received = asyncio.Event()
        provider, connections, server_closed = await self.provider(
            expected, pong_received=pong_received
        )
        stream = provider.stream(complete_text())
        self.addAsyncCleanup(stream.aclose)
        first = await asyncio.wait_for(anext(stream), 1)
        # The server sends Ping after more frames than the client queue can hold.
        # Require a Pong while playback is still paused at the first yield.
        await asyncio.wait_for(pong_received.wait(), 1)
        actual = first + b"".join([chunk async for chunk in stream])
        await asyncio.wait_for(server_closed.wait(), 1)
        self.assertEqual(actual, b"".join(expected))
        self.assertEqual(connections[0].close_code, 1000)
        self.assertEqual(provider.transport_used, "websocket")

    async def test_cancel_at_playback_yield_closes_reader_socket_and_text_source(
        self,
    ) -> None:
        """Given a streaming transport and a slow playback consumer,
        When the consumer cancels at an audio yield,
        Then reader, socket and text source close.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming_backpressure.py#L90-L108
        """
        provider, connections, server_closed = await self.provider(
            [pcm(0), pcm(1), pcm(2)], final=False, wait_text_end=False
        )
        source_closed = asyncio.Event()

        async def pending_text():
            try:
                yield "Uma fala ainda sendo gerada. "
                await asyncio.Event().wait()
            finally:
                source_closed.set()

        stream = provider.stream(pending_text())
        self.addAsyncCleanup(stream.aclose)
        self.assertEqual(await asyncio.wait_for(anext(stream), 1), pcm(0))
        await asyncio.wait_for(stream.aclose(), 1)
        await asyncio.wait_for(server_closed.wait(), 1)
        self.assertTrue(source_closed.is_set())
        self.assertEqual(connections[0].close_code, 1000)

    async def test_receive_buffer_respects_total_byte_limit_and_keeps_valid_prefix(
        self,
    ) -> None:
        """Given a streaming transport and a slow playback consumer,
        When received audio exceeds the total byte limit,
        Then buffering stays bounded and valid prefix audio is retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming_backpressure.py#L110-L120
        """
        expected = [pcm(0), pcm(1)]
        provider, _, server_closed = await self.provider(expected + [pcm(2)])
        received = []
        with patch("xupon.adapters.tts.elevenlabs.streaming.MAX_STREAM_BYTES", 9600):
            with self.assertRaisesRegex(VoiceError, "limite permitido"):
                async for chunk in provider.stream(complete_text()):
                    received.append(chunk)
        await asyncio.wait_for(server_closed.wait(), 1)
        self.assertEqual(b"".join(received), b"".join(expected))
        self.assertEqual(provider.transport_used, "websocket")

    async def test_connection_loss_drains_received_audio_then_reports_without_replay(
        self,
    ) -> None:
        """Given a streaming transport and a slow playback consumer,
        When the connection drops after delivering a prefix,
        Then the prefix drains and the failure is reported without replay.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_streaming_backpressure.py#L122-L132
        """
        expected = [pcm(0), pcm(1)]
        provider, _, server_closed = await self.provider(
            expected, final=False, close_error=True
        )
        received = []
        with self.assertRaisesRegex(
            VoiceError, "A conexão de voz foi interrompida"
        ) as caught:
            async for chunk in provider.stream(complete_text()):
                received.append(chunk)
        await asyncio.wait_for(server_closed.wait(), 1)
        self.assertEqual(b"".join(received), b"".join(expected))
        self.assertNotIn("private-provider-detail", str(caught.exception))
        self.assertEqual(provider.transport_used, "websocket")
