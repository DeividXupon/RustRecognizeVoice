"""Behavior tests for waiting audio."""

from unittest.mock import Mock
from tests.support.playback import FakePlayer, wait_until
from xupon.voice_interaction.speech_output.ports import VoiceError

from tests.support.waiting_playback import WaitingFlowFixture


class WaitingFlowTests(WaitingFlowFixture):
    def test_space_during_waiting_stops_preset_and_suppresses_later_tts_for_same_id(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When space is pressed during the preset,
        Then playback stops and later synthesis for that turn is suppressed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L283-L294
        """
        worker, events, player, factory = self.create()
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(1))
        self.assertFalse(worker.start(1, "Resposta atrasada."))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "cancelled")
        worker.api.synthesize.assert_not_called()
        factory.assert_called_once()

    def test_cancel_before_timer_and_shutdown_do_not_play_or_synthesize(self) -> None:
        """Given a voice turn with waiting audio,
        When the timer is cancelled or the worker shuts down,
        Then neither preset playback nor synthesis starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L296-L306
        """
        worker, events, _, factory = self.create(delay=10)
        worker.begin(1)
        worker.cancel(notify=True)
        worker.begin(2)
        worker.close()
        self.assertFalse(worker.waiting_thread.is_alive())
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.start(2, "atrasada"))
        factory.assert_not_called()
        worker.api.synthesize.assert_not_called()

    def test_new_request_wakes_old_timer_without_waiting_its_remaining_delay(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When a new request arrives while a timer is waiting,
        Then the old timer is released immediately.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L308-L317
        """
        worker, events, player, factory = self.create(delay=10)
        worker.begin(1)
        worker.waiting_bank.delay_s = 0
        worker.begin(2)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["id"], 2)
        self.assertEqual(events[-1]["phase"], "waiting")
        factory.assert_called_once()

    def test_filler_failure_does_not_prevent_final_answer_audio(self) -> None:
        """Given a voice turn with waiting audio,
        When filler playback fails,
        Then the final answer can still be spoken.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L319-L331
        """
        player = FakePlayer()
        factory = Mock(side_effect=[RuntimeError("private detail"), player])
        worker, events, _, _ = self.create(factory=factory)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertNotIn("private detail", str(events))
        worker.start(1, "Resposta.")
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")

    def test_synthesis_error_stops_active_filler_and_does_not_stick_muted(self) -> None:
        """Given a voice turn with waiting audio,
        When synthesis fails while filler plays,
        Then active filler stops and subsequent turns are not stuck muted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L333-L345
        """
        worker, events, player, _ = self.create(
            api=Mock(synthesize=Mock(side_effect=VoiceError("quota")))
        )
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.start(1, "Resposta.")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertTrue(player.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
