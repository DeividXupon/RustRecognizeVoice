"""Behavior tests for pipeline."""

import threading
from xupon.voice_interaction.turns.pipeline import ResponseRuntime
from tests.support.turns import (
    wait_until,
    gate,
    FakeHost,
    Answers,
    Voice,
    ResearchAnswers,
)
from tests.support.reply_playback import RuntimeFixture


class RuntimeTests(RuntimeFixture):
    def test_failed_tool_does_not_select_a_success_farewell(self) -> None:
        """Given a streaming reply with observable text and device output,
        When tool execution fails,
        Then a success farewell is not selected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L342-L356
        """
        for tool in ("web", "play_tv"):
            with self.subTest(tool=tool):

                class FailedTool(Answers):
                    async def stream(self, question, history):
                        yield dict(event="research", tool=tool, phase="searching")
                        yield dict(event="research", tool=tool, phase="error")
                        yield "Não consegui concluir o pedido."

                self.events.clear()
                runtime, _, _, _ = self.create(answers=FailedTool())
                runtime.start(self.turn())
                self.assertTrue(wait_until(lambda: self.has("_response_complete")))
                complete = next(
                    e for e in self.events if e["event"] == "_response_complete"
                )
                self.assertIsNone(complete["farewell_kind"])
                runtime.close()

    def test_answer_runtime_forwards_the_turn_conversation_id(self) -> None:
        """Given a streaming reply with observable text and device output,
        When a turn reaches the writer,
        Then the request retains the turn's conversation ID.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L358-L372
        """
        contexts = []

        class ContextAnswers(Answers):
            async def stream(self, question, history, conversation_id=None):
                contexts.append((question, history, conversation_id))
                yield "Resposta."

        runtime, _, _, _ = self.create(answers=ContextAnswers())
        turn = self.turn()
        turn.conversation_id = "a" * 32
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(
            contexts, [(turn.question, turn.history, turn.conversation_id)]
        )
        self.assertTrue(self.has("answer", "done"))

    def test_research_notice_waits_for_first_preset_and_precedes_reply_without_overlap(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When research starts while the first preset plays,
        Then the research notice follows the preset and precedes the reply without overlap.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L374-L403
        """
        release = threading.Event()
        runtime, host, _, voice = self.create(
            host=FakeHost(False),
            answers=ResearchAnswers(release),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        first = host.begins[0]
        self.assertTrue(self.has("research", "searching"))
        self.assertFalse(self.has("research", "done"))
        self.assertEqual(host.begins, [first])
        host.drain(first)
        self.assertTrue(wait_until(lambda: len(host.begins) == 2))
        second = host.begins[1]
        self.assertTrue(
            wait_until(lambda: "research_preset_started" in turn.metrics.marks)
        )
        self.assertLess(
            turn.metrics.marks["preset_drained"],
            turn.metrics.marks["research_preset_started"],
        )
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(self.has("research", "done"))
        self.assertEqual(host.begins, [first, second])
        host.drain(second)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        final = host.begins[2]
        self.assertTrue(wait_until(lambda: final in host.finishes))
        host.drain(final)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(turn.text, "Resposta pesquisada.")
        self.assertEqual(voice.text, ["Resposta pesquisada."])
        self.assertEqual(
            sum(e.get("message", "").startswith("Vou ampliar") for e in self.events), 1
        )
        self.assertEqual(len(host.begins), 3)

    def test_ready_answer_skips_research_notice_while_first_preset_drains(self) -> None:
        """Given a streaming reply with observable text and device output,
        When the answer becomes ready during the first preset,
        Then queued research speech is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L405-L422
        """
        release = threading.Event()
        runtime, host, _, _ = self.create(
            host=FakeHost(False),
            answers=ResearchAnswers(release),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        first = host.begins[0]
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        host.drain(first)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        self.assertNotIn("research_preset_started", turn.metrics.marks)
        reply = host.begins[1]
        self.assertTrue(wait_until(lambda: reply in host.finishes))
        host.drain(reply)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 2)

    def test_research_started_after_first_preset_can_announce_once(self) -> None:
        """Given a streaming reply with observable text and device output,
        When research begins after the first preset finishes,
        Then one research announcement can play.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L424-L438
        """
        release, start_research = threading.Event(), threading.Event()
        runtime, host, _, _ = self.create(
            answers=ResearchAnswers(release, start_research),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        self.assertFalse(self.has("research"))
        self.assertEqual(len(host.begins), 1)
        start_research.set()
        self.assertTrue(
            wait_until(lambda: "research_preset_drained" in turn.metrics.marks)
        )
        self.assertEqual(len(host.begins), 2)
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 3)

    def test_tts_connection_waits_for_reply_text_while_research_uses_local_presets(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When research precedes reply text,
        Then local presets can play before the TTS connection opens.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L440-L461
        """
        release = threading.Event()

        class TrackingVoice(Voice):
            calls = 0

            async def stream(self, text):
                self.calls += 1
                async for pcm in super().stream(text):
                    yield pcm

        voice = TrackingVoice()
        runtime, host, _, _ = self.create(
            answers=ResearchAnswers(release), voice=voice, bank=self.bank(research=True)
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(
            wait_until(lambda: "research_preset_drained" in turn.metrics.marks)
        )
        self.assertEqual(len(host.begins), 2)
        self.assertEqual(voice.calls, 0)
        self.assertEqual(voice.text, [])
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(voice.calls, 1)
        self.assertEqual(voice.text, ["Resposta pesquisada."])
        self.assertEqual(len(host.begins), 3)

    def test_space_suppresses_research_notice_but_keeps_research_and_answer(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When space interrupts a research announcement,
        Then research and written output continue while the announcement stops.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L463-L478
        """
        release = threading.Event()
        runtime, host, answers, _ = self.create(
            host=FakeHost(False),
            answers=ResearchAnswers(release),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: host.active is None and turn.suppressed))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("research", "done"))
        self.assertTrue(self.has("answer", "done"))
        self.assertFalse(answers.cancelled.is_set())
        self.assertEqual(len(host.begins), 1)
        self.assertNotIn("research_preset_started", turn.metrics.marks)

    def test_cancel_during_research_notice_stops_network_and_current_audio(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When the whole turn is cancelled during research audio,
        Then network work and current output stop.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L480-L497
        """
        release = threading.Event()
        runtime, host, answers, _ = self.create(
            host=FakeHost(False),
            answers=ResearchAnswers(release),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        host.drain(host.begins[0])
        self.assertTrue(
            wait_until(lambda: "research_preset_started" in turn.metrics.marks)
        )
        research_id = host.begins[1]
        runtime.cancel()
        self.assertTrue(wait_until(lambda: turn.cancelled and host.active is None))
        self.assertTrue(answers.cancelled.wait(1))
        self.assertIn(research_id, host.cancels)
        release.set()
        self.assertFalse(self.has("answer", "done"))
        self.assertFalse(self.has("voice", "playing"))
        self.assertEqual(len(host.begins), 2)

    def test_failed_research_skips_announcement_and_no_voice_still_reports_research(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When research fails or voice is disabled,
        Then failure skips the success announcement and text-only mode still reports research.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L499-L518
        """
        release = threading.Event()
        runtime, host, _, _ = self.create(
            answers=ResearchAnswers(release, research_phase="error"),
            bank=self.bank(research=True),
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("research", "error"))
        self.assertNotIn("research_preset_started", turn.metrics.marks)
        self.assertEqual(len(host.begins), 2)
        events = []
        text_runtime = ResponseRuntime(
            FakeHost(),
            ResearchAnswers(release),
            None,
            self.bank(research=True),
            lambda event, **fields: events.append(dict(event=event, **fields)),
        )
        self.addCleanup(text_runtime.close)
        text_runtime.start(self.turn(2))
        self.assertTrue(
            wait_until(lambda: any(e["event"] == "_response_complete" for e in events))
        )
        self.assertEqual(
            [e["phase"] for e in events if e["event"] == "research"],
            ["searching", "done"],
        )
        self.assertFalse(any(e["event"] == "voice" for e in events))

    def test_error_after_original_preset_does_not_hang_waiting_for_research(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When an error follows the original waiting preset,
        Then the reply exits without waiting indefinitely for research.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L520-L534
        """
        release = threading.Event()

        class FailingAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                raise RuntimeError("private error")
                yield ""

        runtime, host, _, _ = self.create(
            answers=FailingAnswers(), bank=self.bank(research=True)
        )
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "error"))
        self.assertEqual(len(host.begins), 1)
