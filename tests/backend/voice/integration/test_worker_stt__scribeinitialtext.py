"""Exercise speech provider selection in both worker modes using synthetic inputs."""

import unittest
from tests.support.recognition import FakeApi, SILENCE, VOICE, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber


class ScribeInitialTextTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.api.initial_text_timeout_s = 5.0
        self.now = 0.0
        self.events = []
        self.transcriber = CommandTranscriber(
            self.api,
            lambda event, **fields: self.events.append({"event": event, **fields}),
            capture,
            clock=lambda: self.now,
        )
        self.addCleanup(self.transcriber.close)
        self.transcriber.start(1, 0)
        self.transcriber.feed(1, VOICE * 6)
        self.stream = self.api.streams[0]
        self.stream.callback({"kind": "streaming"})
        self.transcriber.poll()

    def test_waits_for_initial_scribe_buffer_then_uses_two_seconds_after_text(
        self,
    ) -> None:
        """Given an active Scribe stream,
        When the first partial takes time and later stops changing,
        Then the initial buffer is allowed and two seconds apply after new text.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L34-L53
        """
        self.now = 2.1
        self.transcriber.feed(2, VOICE * 10)
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.assertFalse(self.stream.finished)
        self.now = 2.5
        self.stream.callback({"kind": "partial", "text": "Acenda a luz"})
        self.transcriber.poll()
        self.now = 3.5
        self.stream.callback({"kind": "partial", "text": "Acenda a luz"})
        self.transcriber.poll()  # Repeated text must leave the deadline unchanged.
        self.now = 4.499
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.now = 4.5
        self.transcriber.poll()
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "words")
        self.assertTrue(self.stream.finished)

    def test_initial_text_window_remains_bounded_and_beeps_at_its_half(self) -> None:
        """Given an active Scribe stream,
        When the initial text window reaches its midpoint then deadline,
        Then one warning precedes bounded completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L55-L71
        """
        self.now = 1.0
        self.transcriber.poll()
        self.assertFalse(any(event["event"] == "waiting_beep" for event in self.events))
        self.now = 2.5
        self.transcriber.poll()
        beeps = [event for event in self.events if event["event"] == "waiting_beep"]
        self.assertEqual(len(beeps), 1)
        self.assertEqual(beeps[0]["reason"], "Sem texto novo · 2500ms")
        self.now = 4.999
        self.transcriber.poll()
        self.assertFalse(self.transcriber.capture.done)
        self.now = 5.0
        self.transcriber.poll()
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "words")
        self.assertTrue(self.stream.finished)

    def test_initial_scribe_buffer_does_not_extend_local_silence_endpoint(self) -> None:
        """Given an active Scribe stream,
        When the input becomes silent during the initial provider buffer,
        Then the local silence endpoint still finishes capture.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L73-L77
        """
        self.transcriber.feed(2, SILENCE * 32)
        self.assertTrue(self.transcriber.capture.done)
        self.assertEqual(self.transcriber.capture.reason, "silence")
        self.assertTrue(self.stream.finished)
