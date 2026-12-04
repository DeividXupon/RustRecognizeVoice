"""Behavior tests for waiting audio."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

from tests.support.playback import FakePlayer, wait_until, wav
from tests.support.waiting_playback import WaitingFlowFixture
from xupon.voice_interaction.speech_output.legacy import VoiceWorker


class WaitingFlowTests(WaitingFlowFixture):
    def assert_reply_done(
        self, worker: VoiceWorker, events: list[dict[str, object]]
    ) -> None:
        """Poll for the terminal event after the batch worker releases its temporary WAV."""

        def completed() -> bool:
            """Read the end of the public event sequence."""
            worker.poll()
            return bool(events) and events[-1].get("phase") == "done"

        self.assertTrue(wait_until(completed), events)
        self.assertFalse(worker.output_active.is_set())

    def test_only_batch_reply_reports_caption_clock(self) -> None:
        """Given a local filler and a synthesized reply with known duration,
        When each is played by the batch worker,
        Then only the reply publishes its audible position and duration for captions.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """
        filler, reply = FakePlayer(), FakePlayer()
        for player in (filler, reply):
            player.voice_level = -16.0
            player.position_seconds = 0.25
            player.envelope = SimpleNamespace(duration=1.0)
        factory = Mock(side_effect=[filler, reply])
        worker, events, _, _ = self.create(factory=factory)
        self.assertTrue(worker.begin(1))

        def latest_playback() -> dict[str, object] | None:
            """Poll the worker for the most recent audible output meter."""
            worker.poll()
            return next((e for e in reversed(events) if e.get("playing")), None)

        self.assertTrue(wait_until(lambda: latest_playback() is not None))
        self.assertNotIn("reply_timing", latest_playback())
        self.assertTrue(worker.start(1, "Uma resposta falada."))
        filler.active = False
        self.assertTrue(wait_until(lambda: "reply_timing" in (latest_playback() or {})))
        self.assertEqual(
            latest_playback()["reply_timing"], {"played_ms": 250, "duration_ms": 1000}
        )
        reply.active = False
        self.assert_reply_done(worker, events)

    def test_research_notice_is_once_after_initial_filler_and_does_not_overlap_final(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When research starts after initial filler,
        Then only one research notice plays and it avoids overlap with final speech.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L155-L182
        """
        initial, research, final = FakePlayer(), FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, research, final])
        worker, events, _, _ = self.create(factory=factory, research=True)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        self.assertTrue(worker.note_research(1, "searching"))
        self.assertTrue(worker.note_research(1, "done"))
        self.assertFalse(worker.note_research(9, "done"))
        self.assertFalse(worker.note_research(1, "invalid"))
        self.assertEqual(factory.call_count, 1)
        initial.active = False
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(initial.stopped.is_set())
        self.assertEqual(factory.call_args.args[0].name, "research.wav")
        self.assertEqual(worker.waiting_bank.last_id, "hmm")
        worker.start(1, "Resposta pesquisada.")
        self.assertTrue(wait_until(worker.request.ready.is_set))
        self.assertEqual(factory.call_count, 2)
        research.active = False
        self.assertTrue(wait_until(lambda: factory.call_count == 3))
        self.assertTrue(research.stopped.is_set())
        final.active = False
        self.assert_reply_done(worker, events)
        self.assertEqual(
            sum(e.get("message", "").startswith("Vou ampliar") for e in events), 1
        )
        self.assertEqual(
            [e["phase"] for e in events],
            [
                "generating",
                "waiting",
                "generating",
                "waiting",
                "generating",
                "playing",
                "done",
            ],
        )

    def test_research_ready_text_skips_second_notice_even_if_tts_is_still_busy(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When text is ready while TTS is still busy,
        Then the second research notice is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L184-L206
        """
        release = threading.Event()
        initial, final = FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, final])

        def synthesize(*_):
            release.wait(2)
            return wav()

        worker, events, _, _ = self.create(
            api=Mock(synthesize=synthesize), factory=factory, research=True
        )
        self.addCleanup(release.set)
        worker.begin(1)
        worker.note_research(1, "searching")
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        worker.start(1, "Resposta pronta.")
        initial.active = False
        self.assertTrue(initial.stopped.wait(1))
        self.assertEqual(factory.call_count, 1)
        release.set()
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertNotEqual(factory.call_args.args[0].name, "research.wav")
        final.active = False
        self.assert_reply_done(worker, events)
        self.assertFalse(
            any(e.get("message", "").startswith("Vou ampliar") for e in events)
        )

    def test_research_wait_after_initial_clip_is_cancelled_and_never_leaks_to_next_turn(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When the turn is cancelled after the initial clip,
        Then pending research audio cannot leak into the next turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L208-L225
        """
        initial, newer = FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, newer])
        worker, _, _, _ = self.create(factory=factory, research=True)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        initial.active = False
        self.assertTrue(initial.stopped.wait(1))
        old = worker.request
        worker.begin(2)
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(old.cancelled.is_set())
        self.assertFalse(worker.note_research(1, "searching"))
        self.assertEqual(factory.call_args.args[0].name, "preset.wav")
        worker.cancel(notify=True)
        self.assertTrue(newer.stopped.wait(1))
        self.assertFalse(worker.note_research(2, "searching"))
        self.assertEqual(factory.call_count, 2)

    def test_one_filler_covers_llm_and_tts_wait_without_overlap_and_keeps_echo_guard(
        self,
    ) -> None:
        """Given a voice turn with waiting audio,
        When both model and synthesis take time,
        Then one filler covers the wait without overlap and respects the echo guard.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L227-L267
        """
        release = threading.Event()
        synthesized = threading.Event()
        filler, final = FakePlayer(), FakePlayer()

        def synthesize(*_):
            release.wait(2)
            synthesized.set()
            return wav()

        def play(path, _backend):
            self.assertTrue(worker.muted)
            if path.name == "preset.wav":
                return filler
            self.assertTrue(filler.stopped.is_set())
            return final

        factory = Mock(side_effect=play)
        worker, events, _, _ = self.create(
            api=Mock(synthesize=synthesize), factory=factory
        )
        try:
            worker.begin(1)
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["phase"], "waiting")
            self.assertTrue(worker.muted)
            worker.start(1, "Resposta.")
            release.set()
            self.assertTrue(synthesized.wait(1))
            self.assertEqual(factory.call_count, 1)
            filler.active = False
            self.assertTrue(wait_until(lambda: factory.call_count == 2))
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["phase"], "playing")
            final.active = False
            self.assert_reply_done(worker, events)
            self.assertEqual(
                [e["phase"] for e in events],
                ["generating", "waiting", "generating", "playing", "done"],
            )
            self.assertTrue(worker.muted)
            self.assertEqual(factory.call_count, 2)
        finally:
            release.set()

    def test_fast_final_audio_skips_delayed_filler_entirely(self) -> None:
        """Given a voice turn with waiting audio,
        When final audio is ready before the filler delay,
        Then no waiting clip plays.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L269-L281
        """
        worker, events, player, factory = self.create(delay=10)
        worker.begin(1)
        worker.start(1, "Resposta rápida.")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")
        player.active = False
        self.assert_reply_done(worker, events)
        self.assertNotIn("waiting", [e["phase"] for e in events])
        factory.assert_called_once()
        self.assertIsNone(worker.waiting_bank.last_id)
