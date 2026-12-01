"""Offline provider failover contracts using synthetic adapters."""

import threading
import unittest
from dataclasses import replace

from xupon.bootstrap.providers import Modes, Providers
from xupon.voice_interaction.speech_output.ports import VoiceError


class VoiceCascadeTests(unittest.IsolatedAsyncioTestCase):
    async def test_voice_reserve_receives_complete_reply(self):
        """Given a primary that consumes text before reporting a credential error,
        When a streaming or batch reply is requested,
        Then the selected reserve receives the complete reply once.

        Source: docs/engineering/providers.md#provider-cascades
        """
        calls = []

        class Voice:
            def __init__(self, name):
                self.name = name

            def synthesize(self, text, cancelled):
                calls.append((self.name, text))
                if self.name == "elevenlabs":
                    raise VoiceError("invalid token")
                return b"audio"

            async def stream(self, source):
                yield self.synthesize("".join([part async for part in source]), None)

            async def aclose(self):
                pass

        async def source():
            yield "one "
            yield "two"

        registry = Providers.from_config()
        registry = replace(
            registry,
            settings=replace(
                registry.settings, tts="elevenlabs", fallbacks={"tts": ("piper",)}
            ),
            voices={
                name: Modes(lambda n=name: Voice(n), lambda n=name: Voice(n))
                for name in ("elevenlabs", "piper")
            },
        )
        stream = registry.synthesizer(streaming=True)
        self.addAsyncCleanup(stream.aclose)
        self.assertEqual([part async for part in stream.stream(source())], [b"audio"])
        self.assertEqual(
            registry.synthesizer(streaming=False).synthesize(
                "one two", threading.Event()
            ),
            b"audio",
        )
        self.assertEqual(calls, [("elevenlabs", "one two"), ("piper", "one two")] * 2)

    async def test_stream_failure_after_delivery_never_replays(self):
        """Given a synthesizer or writer that fails after delivering one chunk,
        When the consumer requests more output,
        Then the original failure propagates without initializing the reserve.

        Source: docs/engineering/providers.md#provider-cascades
        """
        from unittest.mock import Mock
        from xupon.conversation.routing.cascade import WriterCascade
        from xupon.voice_interaction.speech_output.cascade import StreamingVoiceCascade

        class Broken:
            async def stream(self, source):
                yield b"first"
                raise VoiceError("disconnected")

            async def write(self, text, history, evidence, **options):
                yield "first"
                raise VoiceError("disconnected")

            async def aclose(self):
                pass

        async def text():
            yield "complete"

        backup = Mock()
        factories = {"primary": Broken, "reserve": backup}
        for chain, method in (
            (
                StreamingVoiceCascade(factories, "tts"),
                lambda adapter: adapter.stream(text()),
            ),
            (
                WriterCascade(factories, "writer"),
                lambda adapter: adapter.write("hello", []),
            ),
        ):
            chunks = []
            with self.assertRaisesRegex(VoiceError, "disconnected"):
                async for chunk in method(chain):
                    chunks.append(chunk)
            self.assertEqual(len(chunks), 1)
            await chain.aclose()
        backup.assert_not_called()

    async def test_intent_attempt_order_and_exhaustion(self):
        """Given an unavailable primary and an unavailable first reserve,
        When a model call is made twice and the last reserve later fails,
        Then each call starts at the primary and preserves the last provider error.

        Source: docs/engineering/providers.md#provider-cascades
        """
        from unittest.mock import AsyncMock, Mock
        from xupon.conversation.routing.cascade import RouterCascade

        calls = []

        class Router:
            def __init__(self, name):
                self.name = name

            async def classify(self, *args):
                calls.append(self.name)
                if self.name != "last" or len(calls) > 3:
                    raise RuntimeError(self.name)
                return ()

            aclose = AsyncMock()

        factories = {
            n: Mock(return_value=Router(n)) for n in ("first", "middle", "last")
        }
        router = RouterCascade(factories, "routing")
        await router.classify("a", [])
        with self.assertRaisesRegex(RuntimeError, "last"):
            await router.classify("b", [])
        self.assertEqual(calls, list(factories) * 2)
        await router.aclose()
        for factory in factories.values():
            factory.assert_called_once()


class InputCascadeTests(unittest.TestCase):
    def test_stt_replays_audio_and_fences_failed_callbacks(self):
        """Given a credential failure followed by a recognizer that errors at finish,
        When the last configured adapter transcribes the replay,
        Then it receives all PCM and the caller sees only its final transcript.

        Source: docs/engineering/providers.md#provider-cascades
        """
        from queue import Queue
        from unittest.mock import Mock
        from xupon.voice_interaction.speech_input.cascade import RecognitionCascade

        calls = []

        class Recognizer:
            smart_turn = True
            provider = model = "fixture"

            def __init__(self, name):
                self.name = name

            def open_stream(self, callback):
                audio = bytearray()

                class Stream:
                    send = audio.extend

                    def finish(stream):
                        calls.append((self.name, bytes(audio)))
                        callback(
                            {"kind": "error", "message": "token"}
                            if self.name == "google"
                            else {"kind": "done", "text": "hello"}
                        )

                    def cancel(stream):
                        callback({"kind": "done", "text": "obsolete"})

                return Stream()

            def close(self):
                pass

        chain = RecognitionCascade(
            {
                "elevenlabs": Mock(side_effect=ValueError("missing token")),
                "google": lambda: Recognizer("google"),
                "uncloseai": lambda: Recognizer("uncloseai"),
            },
            True,
        )
        self.addCleanup(chain.close)
        results = Queue()
        stream = chain.open_stream(results.put)
        stream.send(b"ab")
        stream.send(b"cd")
        stream.finish()
        for _ in range(2):
            self.assertEqual(results.get(timeout=2)["kind"], "retrying")
        self.assertEqual(results.get(timeout=2), {"kind": "done", "text": "hello"})
        chain.close()
        self.assertTrue(results.empty())
        self.assertEqual(calls, [("google", b"abcd"), ("uncloseai", b"abcd")])

    def test_unknown_speaker_and_cancellation_stop_chain(self):
        """Given speaker identification returning unknown or a cancelled request,
        When the cascade receives the utterance,
        Then it keeps the unknown result and never calls a backup for cancellation.

        Source: docs/engineering/providers.md#provider-cascades
        """
        from unittest.mock import Mock
        from xupon.features.people.cascade import SpeakerCascade
        from xupon.features.people.identification import SpeakerCancelled

        primary, backup = Mock(), Mock()
        primary.identify.side_effect = [{"phase": "unknown"}, {"phase": "error"}]
        backup.identify.return_value = {"phase": "known"}
        chain = SpeakerCascade(
            {"primary": lambda: primary, "backup": lambda: backup}, "speaker"
        )
        cancelled = threading.Event()
        self.assertEqual(chain.identify(b"pcm", cancelled), {"phase": "unknown"})
        self.assertEqual(chain.identify(b"pcm", cancelled), {"phase": "known"})
        cancelled.set()
        with self.assertRaises(SpeakerCancelled):
            chain.identify(b"pcm", cancelled)
        self.assertEqual(primary.identify.call_count, 2)
        backup.identify.assert_called_once()
