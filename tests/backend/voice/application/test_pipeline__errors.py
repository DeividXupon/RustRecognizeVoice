"""Behavior tests for pipeline."""

import json
from pathlib import Path
import threading
from tests.support.turns import PCM, wait_until, gate, FakeHost, Answers, Voice
from tests.support.reply_playback import RuntimeFixture


class RuntimeTests(RuntimeFixture):
    def test_tts_error_before_first_audio_preserves_started_preset_until_drained(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When TTS fails before producing audio during a preset,
        Then the already playing preset drains normally.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L692-L700
        """
        _, host, preset_id = self.failed_reply_during_preset("tts")
        self.assertTrue(self.has("answer", "done"))
        host.drain(preset_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(host.begins, [preset_id])
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["outcome"], "voice_error")
        self.assertFalse(self.has("voice", "playing"))

    def test_llm_error_preserves_started_preset_until_drained(self) -> None:
        """Given a streaming reply with observable text and device output,
        When the writer fails during preset playback,
        Then the started preset drains before cleanup.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L702-L709
        """
        _, host, preset_id = self.failed_reply_during_preset("llm")
        host.drain(preset_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(host.begins, [preset_id])
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["outcome"], "answer_error")
        self.assertFalse(self.has("answer", "done"))

    def test_space_can_cancel_preset_drain_after_tts_error(self) -> None:
        """Given a streaming reply with observable text and device output,
        When space is pressed while a preset drains after synthesis failure,
        Then the pending playback can still be cancelled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L711-L719
        """
        runtime, host, preset_id = self.failed_reply_during_preset("tts")
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertIn(preset_id, host.cancels)
        self.assertIsNone(host.active)
        self.assertTrue(self.has("voice", "cancelled"))
        self.assertTrue(self.has("answer", "done"))
        self.assertEqual(host.begins, [preset_id])

    def test_synthesis_failure_after_audio_preserves_text_and_does_not_retry(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When synthesis fails after producing some audio,
        Then text survives and synthesis is not restarted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L721-L731
        """
        runtime, host, answers, voice = self.create(voice=Voice(error=True))
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))
        self.assertFalse(self.has("voice", "done"))
        self.assertNotIn("detalhe privado", str(self.events))
        self.assertEqual(len(host.begins), 1)
        self.assertEqual(len(answers.calls), 1)
        self.assertIsNone(host.active)

    def test_llm_failure_cancels_incomplete_voice_and_keeps_partial_text(self) -> None:
        """Given a streaming reply with observable text and device output,
        When the writer fails with a partial answer,
        Then incomplete audio stops and visible partial text is retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L733-L743
        """
        runtime, host, _, _ = self.create(answers=Answers(error=True))
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "error"))
        self.assertTrue(self.has("voice", "cancelled"))
        self.assertFalse(self.has("answer", "done"))
        errors = [e for e in self.events if e.get("phase") == "error"]
        self.assertEqual(errors[0]["text"], "Primeira frase.")
        self.assertNotIn("detalhe privado", str(self.events))
        self.assertTrue(wait_until(lambda: host.active is None))

    def test_backpressure_bounds_tts_while_preset_owns_output_and_cancel_unblocks(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When a preset blocks output while synthesis fills its queue,
        Then backpressure bounds production and cancellation releases it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L745-L762
        """
        release = threading.Event()

        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                yield "Resposta."

        runtime, host, _, voice = self.create(
            host=FakeHost(False),
            answers=DelayedAnswers(),
            voice=Voice(burst=100),
            bank=self.bank(),
            queue_chunks=2,
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        release.set()
        self.assertTrue(wait_until(lambda: voice.produced >= 4))
        self.assertLessEqual(voice.produced, 4)
        runtime.cancel()
        self.assertTrue(wait_until(lambda: turn.cancelled and host.active is None))
        self.assertTrue(voice.finished.wait(1))
        self.assertFalse(self.has("voice", "done"))

    def test_tts_failure_with_full_text_queue_does_not_block_end_of_llm(self) -> None:
        """Given a streaming reply with observable text and device output,
        When TTS fails with the text queue full,
        Then the writer can still finish.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L764-L785
        """
        release = threading.Event()
        sent = threading.Event()

        class ManyDeltas(Answers):
            async def stream(self, question, history):
                # One delta is in progress while 64 more fill the queue.
                for _ in range(65):
                    yield "palavra "
                sent.set()

        class DelayedFailure(Voice):
            async def stream(self, text):
                async for part in text:
                    await gate(release)
                    raise RuntimeError("TTS indisponível")
                    yield PCM

        runtime, _, _, _ = self.create(answers=ManyDeltas(), voice=DelayedFailure())
        runtime.start(self.turn())
        self.assertTrue(sent.wait(2))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))

    def test_metrics_write_once_without_user_text(self) -> None:
        """Given a streaming reply with observable text and device output,
        When metrics are finalized repeatedly,
        Then one timing record is written without user text.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L787-L801
        """
        runtime, _, _, _ = self.create()
        turn = self.turn(text="conteúdo privado")
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(wait_until(lambda: turn.metrics.written))
        turn.metrics.finish("another")
        self.assertTrue(
            wait_until(
                lambda: (
                    Path(turn.metrics.path).is_file()
                    and bool(Path(turn.metrics.path).read_text().strip())
                )
            )
        )
        text = Path(turn.metrics.path).read_text()
        rows = text.splitlines()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("conteúdo privado", text)
        self.assertNotIn("Primeira frase", text)
        self.assertIn("reply_started", json.loads(rows[0])["marks_ms"])
