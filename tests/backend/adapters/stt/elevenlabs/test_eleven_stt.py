"""Behavior tests for eleven stt."""

import asyncio
import base64
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from websockets.exceptions import InvalidStatus
from xupon.adapters.stt.elevenlabs.recognizer import (
    CHUNK_BYTES,
    ElevenSpeech,
    MIN_AUDIO_BYTES,
    SpeechError,
)


class FakeSocket:
    def __init__(self, final="Olá, mundo!", initial=None, on_audio=None):
        self.final = final
        self.initial = (
            initial if initial is not None else [{"message_type": "session_started"}]
        )
        self.on_audio = on_audio
        self.sent = []
        self.closed = threading.Event()
        self.ready = threading.Event()
        self.messages = self.loop = None
        self.connect_args = None

    async def connect(self, url, **kwargs):
        self.connect_args = (url, kwargs)
        self.loop = asyncio.get_running_loop()
        self.messages = asyncio.Queue()
        for message in self.initial:
            self.messages.put_nowait(json.dumps(message))
        self.ready.set()
        return self

    async def send(self, data):
        message = json.loads(data)
        self.sent.append(message)
        if message["commit"] and self.final is not None:
            self.messages.put_nowait(
                json.dumps({"message_type": "committed_transcript", "text": self.final})
            )
        elif self.on_audio is not None:
            self.on_audio(self, message)

    async def recv(self):
        message = await self.messages.get()
        if isinstance(message, Exception):
            raise message
        return message

    async def close(self):
        self.closed.set()

    def emit(self, **message):
        self.loop.call_soon_threadsafe(self.messages.put_nowait, json.dumps(message))


class ElevenSpeechTests(unittest.TestCase):
    def setUp(self):
        self.apis = []
        self.streams = []

    def tearDown(self):
        for api in self.apis:
            api.close()
        for stream in self.streams:
            stream.thread.join(2)
            self.assertFalse(
                stream.thread.is_alive(), "thread de transcrição não encerrou"
            )

    def start(self, socket=None, **kwargs):
        socket = socket or FakeSocket()
        events = []
        api = ElevenSpeech(
            api_key="not-a-real-key", ws_connect=socket.connect, **kwargs
        )
        self.apis.append(api)
        stream = api.open_stream(events.append)
        self.streams.append(stream)
        self.assertTrue(socket.ready.wait(2))
        self.wait_for(lambda: bool(events) or stream.finished.is_set())
        return socket, api, stream, events

    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertTrue(predicate())

    def test_default_model_language_manual_commit_and_key_only_in_header(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a default recognition stream opens,
        Then the model, language and manual commit are set and the key appears only in the header.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L86-L99
        """
        socket, _, stream, events = self.start()
        stream.send(b"\x01\x00" * 1600)
        stream.finish()
        self.assertTrue(stream.finished.wait(2))
        url, options = socket.connect_args
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(
            query,
            {
                "model_id": ["scribe_v3_live"],
                "audio_format": ["pcm_16000"],
                "language_code": ["pt"],
                "commit_strategy": ["manual"],
            },
        )
        self.assertNotIn("not-a-real-key", url)
        self.assertEqual(
            options["additional_headers"], {"xi-api-key": "not-a-real-key"}
        )
        self.assertEqual(events[0], {"kind": "streaming"})
        self.assertEqual(events[-1], {"kind": "done", "text": "Olá, mundo!"})
        self.assertTrue(socket.closed.is_set())

    def test_short_command_keeps_original_audio_and_adds_only_trailing_silence(
        self,
    ) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a short command finishes,
        Then original samples are preserved and silence is appended only at the end.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L101-L113
        """
        socket, _, stream, _ = self.start()
        pcm = b"\x12\x34" * 3200
        stream.send(pcm)
        stream.finish()
        self.assertTrue(stream.finished.wait(2))
        received = b"".join(
            base64.b64decode(message["audio_base_64"]) for message in socket.sent
        )
        self.assertEqual(received, pcm + bytes(MIN_AUDIO_BYTES - len(pcm)))
        self.assertEqual(
            socket.sent[-1],
            {
                "message_type": "input_audio_chunk",
                "audio_base_64": "",
                "sample_rate": 16000,
                "commit": True,
            },
        )
        self.assertEqual(sum(message["commit"] for message in socket.sent), 1)
        self.assertTrue(
            all(
                len(base64.b64decode(message["audio_base_64"])) <= CHUNK_BYTES
                for message in socket.sent
            )
        )

    def test_long_command_is_not_padded_and_queue_drains_before_commit(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a long command finishes,
        Then the queue drains before commit without padding.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L115-L123
        """
        socket, _, stream, _ = self.start()
        pcm = b"\x01\x00" * 40000
        stream.send(pcm)
        stream.finish()
        self.assertTrue(stream.finished.wait(2))
        received = b"".join(
            base64.b64decode(message["audio_base_64"]) for message in socket.sent
        )
        self.assertEqual(received, pcm)
        self.assertTrue(socket.sent[-1]["commit"])

    def test_partial_replaces_partial_and_only_committed_text_is_final(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When partials change before commitment,
        Then each replaces the previous partial and only committed text is final.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L125-L136
        """
        socket, _, stream, events = self.start()
        socket.emit(message_type="partial_transcript", text="ol")
        socket.emit(message_type="partial_transcript", text="Olá, mu")
        self.wait_for(lambda: len(events) >= 3)
        self.assertEqual(
            [event["text"] for event in events if event["kind"] == "partial"],
            ["ol", "Olá, mu"],
        )
        self.assertFalse(any(event["kind"] == "done" for event in events))
        stream.send(b"\x01\x00" * 8000)
        stream.finish()
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(events[-1], {"kind": "done", "text": "Olá, mundo!"})

    def test_early_segment_does_not_end_turn_and_timestamp_event_is_not_duplicated(
        self,
    ) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When the provider reports an early segment and a timestamp update,
        Then the turn stays open and the segment is not duplicated.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L138-L149
        """
        socket, _, stream, events = self.start(FakeSocket(final="Segunda frase."))
        socket.emit(message_type="committed_transcript", text="Primeira frase.")
        socket.emit(
            message_type="committed_transcript_with_timestamps",
            text="Primeira frase.",
            words=[],
        )
        socket.emit(message_type="partial_transcript", text="Segunda")
        self.wait_for(lambda: len(events) >= 3)
        self.assertEqual(
            events[-1], {"kind": "partial", "text": "Primeira frase. Segunda"}
        )
        self.assertFalse(any(event["kind"] == "done" for event in events))
        stream.send(bytes(8000))
        stream.finish()
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(
            events[-1], {"kind": "done", "text": "Primeira frase. Segunda frase."}
        )

    def test_keepalive_does_not_erase_committed_text(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a keepalive follows committed text,
        Then the committed transcript survives.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L151-L156
        """
        socket, _, _, events = self.start()
        socket.emit(message_type="committed_transcript", text="Primeira frase.")
        socket.emit(message_type="partial_transcript", text="")
        self.wait_for(lambda: len(events) >= 3)
        self.assertEqual(events[-1]["text"], "Primeira frase.")

    def test_api_errors_are_sanitized_and_no_done_is_emitted(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When the provider reports an API error,
        Then the callback carries a display-safe message and redacted provider diagnostics.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L158-L168
        """
        for kind in (
            "auth_error",
            "quota_exceeded",
            "unaccepted_terms",
            "rate_limited",
            "input_error",
            "invalid_request",
            "queue_overflow",
            "commit_throttled",
        ):
            with self.subTest(kind=kind):
                socket, _, stream, events = self.start()
                socket.emit(message_type=kind, error="remote secret not-a-real-key")
                self.assertTrue(stream.finished.wait(2))
                self.assertEqual(events[-1]["kind"], "error")
                self.assertNotIn("secret", events[-1]["message"])
                self.assertNotIn("not-a-real-key", events[-1]["message"])
                self.assertEqual(
                    events[-1]["diagnostic"]["body"],
                    {
                        "message_type": kind,
                        "error": "remote secret [REDACTED]",
                    },
                )
                self.assertFalse(any(event["kind"] == "done" for event in events))

    def test_handshake_auth_failure_does_not_announce_streaming(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When authentication fails during handshake,
        Then streaming is never announced.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L170-L177
        """
        socket, _, stream, events = self.start(
            FakeSocket(
                initial=[{"message_type": "auth_error", "error": "not-a-real-key"}]
            )
        )
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("Speech to Text", events[0]["message"])
        self.assertTrue(socket.closed.is_set())

    def test_malformed_payload_is_sanitized(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a malformed provider message arrives,
        Then the recognizer reports a public error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L179-L184
        """
        socket, _, stream, events = self.start()
        socket.emit(
            message_type="partial_transcript", text={"secret": "not-a-real-key"}
        )
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(events[-1]["kind"], "error")
        self.assertNotIn("secret", events[-1]["message"])

    def test_socket_drop_does_not_promote_uncommitted_text_to_done(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When the socket drops with only partial text,
        Then no final transcript is invented.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L186-L193
        """
        socket, _, stream, events = self.start()
        socket.emit(message_type="partial_transcript", text="comando incompleto")
        socket.loop.call_soon_threadsafe(
            socket.messages.put_nowait, OSError("remote secret")
        )
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(events[-1]["kind"], "error")
        self.assertNotIn("secret", events[-1]["message"])
        self.assertFalse(any(event["kind"] == "done" for event in events))

    def test_cancel_closes_socket_without_error_or_done(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When the stream is cancelled,
        Then the socket closes without a spurious error or completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L195-L203
        """
        socket, _, stream, events = self.start(FakeSocket(final=None))
        stream.send(b"\x01\x00" * 8000)
        stream.finish()
        self.wait_for(lambda: any(message["commit"] for message in socket.sent))
        stream.cancel()
        self.assertTrue(stream.finished.wait(2))
        self.assertTrue(socket.closed.is_set())
        self.assertEqual(events, [{"kind": "streaming"}])

    def test_close_cancels_all_streams_and_disallows_reopen(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When the recognizer closes with open streams,
        Then all streams are cancelled and reopening is refused.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L205-L211
        """
        _, api, stream, events = self.start()
        api.close()
        self.assertTrue(stream.finished.wait(2))
        with self.assertRaises(SpeechError):
            api.open_stream(events.append)
        self.assertEqual(events, [{"kind": "streaming"}])

    def test_backpressure_is_bounded_and_cancelled_without_blocking(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a slow connection fills the audio queue,
        Then buffering stays bounded and cancellation unblocks delivery.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L213-L232
        """
        began = threading.Event()

        async def connecting(*args, **kwargs):
            began.set()
            await asyncio.Future()

        api = ElevenSpeech(api_key="not-a-real-key", ws_connect=connecting)
        self.apis.append(api)
        events = []
        stream = api.open_stream(events.append)
        self.streams.append(stream)
        self.assertTrue(began.wait(2))
        start = time.monotonic()
        with self.assertRaisesRegex(SpeechError, "não acompanhou"):
            stream.send(bytes(CHUNK_BYTES * 51))
        self.assertLess(time.monotonic() - start, 0.2)
        self.assertLessEqual(stream.audio.qsize(), 50)
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(events, [])

    def test_http_auth_error_uses_stt_permission_message(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When authentication fails over HTTP,
        Then the diagnostic identifies the missing STT permission.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L234-L246
        """

        async def rejected(*args, **kwargs):
            raise InvalidStatus(
                SimpleNamespace(status_code=403, reason_phrase="secret")
            )

        api = ElevenSpeech(api_key="not-a-real-key", ws_connect=rejected)
        self.apis.append(api)
        events = []
        stream = api.open_stream(events.append)
        self.streams.append(stream)
        self.assertTrue(stream.finished.wait(2))
        self.assertEqual(events[0]["kind"], "error")
        self.assertIn("Speech to Text", events[0]["message"])
        self.assertNotIn("secret", events[0]["message"])

    def test_explicit_model_and_shared_saved_key(self) -> None:
        """Given a synthetic ElevenLabs STT connection,
        When a saved key and explicit model are configured,
        Then the stream uses the selected model and shared key.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_eleven_stt.py#L248-L257
        """
        with (
            patch(
                "xupon.adapters.stt.elevenlabs.recognizer.credential_location",
                return_value={"api_key_file": "unused"},
            ) as config,
            patch(
                "xupon.adapters.stt.elevenlabs.recognizer.load_api_key",
                return_value="not-a-real-key",
            ) as key,
        ):
            api = ElevenSpeech(model="scribe_v2_realtime")
            self.apis.append(api)
        config.assert_called_once_with()
        key.assert_called_once_with({"api_key_file": "unused"})
        self.assertEqual(api.model, "scribe_v2_realtime")
        with self.assertRaises(SpeechError):
            ElevenSpeech(model="bad-model", api_key="not-a-real-key")
