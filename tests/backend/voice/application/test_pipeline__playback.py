"""Behavior tests for pipeline."""

import asyncio
import threading
from tests.support.turns import wait_until, gate, FakeHost, Answers, Voice
from tests.support.reply_playback import RuntimeFixture


class RuntimeTests(RuntimeFixture):
    def test_audio_starts_before_llm_finishes_and_tags_never_leak_to_display(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When the writer streams text with reaction tags,
        Then audio starts before completion and the panel shows only visible words.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L536-L552
        """
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        self.assertFalse(self.has("answer", "done"))
        self.assertTrue(host.writes)
        self.assertTrue(any("[proud," in part for part in voice.text))
        self.assertFalse(any("[procla" in e.get("text", "") for e in self.events))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("voice", "done"))
        self.assertEqual(turn.text, "Primeira frase. Segunda frase.")
        self.assertEqual(len(host.begins), 1)
        self.assertIsNone(host.active)
        self.assertLess(
            turn.metrics.marks["reply_started"], turn.metrics.marks["llm_done"]
        )

    def test_space_stops_audio_but_allows_remaining_text_to_finish(self) -> None:
        """Given a streaming reply with observable text and device output,
        When space interrupts active playback,
        Then the remaining text still reaches completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L554-L569
        """
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: self.has("voice", "cancelled")))
        self.assertTrue(wait_until(lambda: host.active is None))
        self.assertFalse(answers.cancelled.is_set())
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertEqual(turn.text, "Primeira frase. Segunda frase.")
        self.assertFalse(self.has("voice", "done"))
        self.assertEqual(len(host.begins), 1)

    def test_new_request_cancels_blocked_network_and_old_audio_without_waiting(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When a new request supersedes blocked work,
        Then old network and audio work are cancelled promptly.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L571-L584
        """
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        old, new = self.turn(), self.turn(2, "novo")
        runtime.start(old)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        runtime.start(new)
        self.assertTrue(
            wait_until(lambda: self.has("_response_complete", request_id=2))
        )
        self.assertTrue(answers.cancelled.is_set())
        self.assertTrue(old.cancelled)
        self.assertFalse(self.has("answer", "done", request_id=1))
        self.assertFalse(self.has("voice", "done", request_id=1))
        self.assertTrue(self.has("voice", "done", request_id=2))
        self.assertIsNone(host.active)

    def test_preset_drains_completely_before_ready_reply_starts(self) -> None:
        """Given a streaming reply with observable text and device output,
        When a reply becomes ready during a preset,
        Then its audio starts only after the preset has drained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L586-L610
        """
        release = threading.Event()

        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                yield "Resposta pronta."

        bank = self.bank()
        runtime, host, _, voice = self.create(
            host=FakeHost(False), answers=DelayedAnswers(), bank=bank
        )
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        filler_id = host.begins[0]
        self.assertEqual(bank.last_id, "hmm")
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(wait_until(lambda: voice.produced > 0))
        self.assertEqual(host.begins, [filler_id])
        self.assertFalse(self.has("voice", "playing"))
        host.drain(filler_id)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        reply_id = host.begins[1]
        self.assertTrue(wait_until(lambda: reply_id in host.finishes))
        self.assertFalse(self.has("_response_complete"))
        host.drain(reply_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 2)

    def test_fast_complete_text_skips_preset_even_when_tts_is_still_waiting(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When text finishes quickly but TTS is delayed,
        Then the waiting preset is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L612-L630
        """
        release_voice = threading.Event()
        self.addCleanup(release_voice.set)

        class SlowVoice(Voice):
            async def stream(self, text):
                await gate(release_voice)
                async for pcm in super().stream(text):
                    yield pcm

        runtime, host, _, _ = self.create(bank=self.bank(delay=0.01), voice=SlowVoice())
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(turn.fast_text)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.4), runtime.loop).result(1)
        self.assertFalse(self.has("voice", "waiting"))
        self.assertFalse(host.begins)
        release_voice.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 1)

    def test_fast_first_fragment_does_not_suppress_preset_for_slow_complete_text(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When only the first text fragment is fast,
        Then a slow complete answer can still use a waiting preset.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L632-L651
        """
        release_text, release_voice = threading.Event(), threading.Event()
        self.addCleanup(release_text.set)
        self.addCleanup(release_voice.set)

        class SlowVoice(Voice):
            async def stream(self, text):
                await gate(release_voice)
                async for pcm in super().stream(text):
                    yield pcm

        runtime, _, _, _ = self.create(
            bank=self.bank(delay=0.01), answers=Answers(release_text), voice=SlowVoice()
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: bool(turn.text)))
        self.assertFalse(self.has("answer", "done"))
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        release_text.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertFalse(turn.fast_text)
        release_voice.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))

    def test_fast_reply_skips_pending_preset(self) -> None:
        """Given a streaming reply with observable text and device output,
        When a fast answer completes before preset playback,
        Then the pending preset is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L653-L660
        """
        bank = self.bank(delay=10)
        runtime, host, _, _ = self.create(bank=bank)
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertFalse(self.has("voice", "waiting"))
        self.assertIsNone(bank.last_id)
        self.assertEqual(len(host.begins), 1)
