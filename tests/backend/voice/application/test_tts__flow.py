"""Behavior tests for tts."""

import threading
import unittest
from unittest.mock import Mock, patch
from xupon.voice_interaction.speech_output.playback import PlaybackError
from xupon.voice_interaction.speech_output.legacy import VoiceWorker
from tests.support.playback import wav, wait_until, FakePlayer


class FlowTests(unittest.TestCase):
    def create(self, api=None, factory=None):
        events = []
        player = FakePlayer()
        api = api or Mock(synthesize=Mock(return_value=wav()))
        factory = factory or Mock(return_value=player)
        worker = VoiceWorker(
            api, lambda event, **fields: events.append(fields), player_factory=factory
        )
        self.addCleanup(worker.close)
        return worker, events, player, factory

    def test_completion_waits_for_device_drain_and_cleans_file_and_echo_tail(
        self,
    ) -> None:
        """Given a batch voice worker and controlled player,
        When the last audio bytes reach the player,
        Then completion waits for device drain and cleans the file and echo tail.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L240-L261
        """
        worker, events, player, factory = self.create()
        self.assertFalse(worker.start(1, " "))
        self.assertTrue(worker.start(1, "Olá"))
        self.assertFalse(worker.start(1, "Olá"))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(
            [event["phase"] for event in events], ["generating", "playing"]
        )
        self.assertTrue(worker.muted)
        path = factory.call_args.args[0]
        self.assertTrue(path.is_file())
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "done")
        self.assertFalse(path.exists())
        self.assertTrue(player.stopped.is_set())
        self.assertTrue(worker.muted)
        with patch(
            "xupon.voice_interaction.speech_output.legacy.time.monotonic",
            return_value=worker.muted_until + 1,
        ):
            self.assertFalse(worker.muted)
        factory.assert_called_once()

    def test_space_cancel_stops_device_without_late_done_and_close_is_idempotent(
        self,
    ) -> None:
        """Given a batch voice worker and controlled player,
        When space cancels playback and the worker closes twice,
        Then the player stops without a late completion or double-cleanup failure.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L263-L276
        """
        worker, events, player, _ = self.create()
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(timeout=1))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertNotIn("done", [event["phase"] for event in events])
        worker.close()
        worker.close()
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.start(2, "não pode"))

    def test_cancel_during_http_never_starts_old_audio_and_newest_request_wins(
        self,
    ) -> None:
        """Given a batch voice worker and controlled player,
        When a newer turn cancels HTTP synthesis,
        Then old audio cannot start and the latest turn wins.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L278-L303
        """
        started, release = threading.Event(), threading.Event()
        calls = []

        def synthesize(text, cancelled):
            calls.append(text)
            if text == "antigo":
                started.set()
                release.wait(timeout=2)
            return wav()

        worker, events, player, factory = self.create(Mock(synthesize=synthesize))
        try:
            worker.start(1, "antigo")
            self.assertTrue(started.wait(timeout=1))
            self.assertFalse(worker.muted)
            worker.start(2, "substituído")
            worker.start(3, "novo")
            release.set()
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1], {"id": 3, "phase": "playing"})
            self.assertEqual(calls, ["antigo", "novo"])
            factory.assert_called_once()
        finally:
            release.set()
            worker.close()
        self.assertTrue(player.stopped.is_set())

    def test_closing_during_http_prevents_audio_even_after_response_arrives(
        self,
    ) -> None:
        """Given a batch voice worker and controlled player,
        When the worker closes before HTTP returns,
        Then a late response cannot play.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L305-L322
        """
        started, release = threading.Event(), threading.Event()

        def synthesize(*args):
            started.set()
            release.wait(timeout=2)
            return wav()

        worker, events, _, factory = self.create(Mock(synthesize=synthesize))
        try:
            worker.start(1, "oi")
            self.assertTrue(started.wait(timeout=1))
            worker.close()
            release.set()
            worker.thread.join(timeout=1)
            worker.poll()
            factory.assert_not_called()
            self.assertEqual([event["phase"] for event in events], ["generating"])
        finally:
            release.set()

    def test_native_start_failure_does_not_crash_worker_or_block_next_voice(
        self,
    ) -> None:
        """Given a batch voice worker and controlled player,
        When the native player fails to start,
        Then the worker remains usable for the next spoken reply.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L324-L336
        """
        player = FakePlayer()
        factory = Mock(side_effect=[RuntimeError("private detail"), player])
        worker, events, _, _ = self.create(factory=factory)
        worker.start(1, "primeiro")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertNotIn("private detail", events[-1]["message"])
        worker.start(2, "segundo")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")

    def test_muted_device_explains_missing_sound_and_releases_echo_guard(self) -> None:
        """Given a batch voice worker and controlled player,
        When the output device is muted,
        Then the user gets a diagnostic and the echo guard releases.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L338-L347
        """
        factory = Mock(
            side_effect=PlaybackError("Saída do Windows está muda: Test Speaker")
        )
        worker, events, _, _ = self.create(factory=factory)
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertIn("muda: Test Speaker", events[-1]["message"])
        self.assertTrue(events[-1]["message"].startswith("Voz gerada."))
        self.assertFalse(worker.output_active.is_set())
