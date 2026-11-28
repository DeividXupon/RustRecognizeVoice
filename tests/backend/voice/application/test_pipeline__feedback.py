"""Behavior tests for pipeline."""

import asyncio
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank
from tests.support.turns import PCM, wait_until, FakeHost, Voice
from tests.support.reply_playback import RuntimeFixture


class RuntimeTests(RuntimeFixture):
    def test_eyes_change_at_playback_progress_after_both_tags_have_been_generated(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When two expression tags are produced ahead of playback,
        Then the displayed pose changes with playback progress.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L197-L208
        """
        host = FakeHost(auto_drain=False)
        runtime, _, _, _ = self.create(host=host)
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: bool(host.finishes)))
        self.assertTrue(
            wait_until(lambda: any(e.get("expression") == "proud" for e in self.events))
        )
        self.assertFalse(any(e.get("expression") == "neutral" for e in self.events))
        # The fake provider has delivered two 100 ms chunks and all the text.
        output = host.finishes[0]
        host.events.put(dict(event="progress", turn_id=output, played_frames=4200))
        self.assertTrue(
            wait_until(
                lambda: any(e.get("expression") == "neutral" for e in self.events)
            )
        )
        host.drain(output)

    def test_notification_settings_events_are_forwarded_without_interrupting_answer(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When notification settings arrive during an answer,
        Then they reach the panel while the answer continues.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L210-L221
        """

        class SettingsAnswer:
            async def aclose(self):
                pass

            async def stream(self, question, history):
                yield dict(
                    event="ntfy", phase="searching", message="Preparando", data=None
                )
                yield dict(
                    event="ntfy",
                    phase="done",
                    message="Pronto",
                    data={"selected": "deivid", "people": []},
                )
                yield "Configure o aplicativo no celular."

        runtime, _, _, _ = self.create(answers=SettingsAnswer())
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertEqual(
            [e["phase"] for e in self.events if e["event"] == "ntfy"],
            ["searching", "done"],
        )

    def test_farewell_plays_local_audio_without_an_answer_or_new_followup(self) -> None:
        """Given a streaming reply with observable text and device output,
        When the follow-up window ends with a farewell,
        Then only local audio plays and no new answer or listening window starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L238-L250
        """
        clip = dict(self.bank().clips[0], purpose="farewell")
        bank = WaitingAudioBank([clip])
        runtime, host, answers, voice = self.create(bank=bank)
        runtime.farewell(1, lambda: True)
        self.assertTrue(wait_until(lambda: self.has("voice", "done")))
        self.assertTrue(self.has("farewell_started"))
        self.assertEqual(bank.last_farewell_id, clip["id"])
        self.assertTrue(host.writes)
        self.assertFalse(answers.calls)
        self.assertFalse(voice.text)
        self.assertFalse(self.has("answer"))
        self.assertFalse(self.has("_response_complete"))

    def test_error_notice_plays_local_clip_and_keeps_failure_out_of_history(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When the worker announces failure,
        Then it plays local error audio without adding the error notice to history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L259-L271
        """
        runtime, host, _, voice = self.create(answers=self.failing_answers())
        runtime.error_clip = self.bank().clips[0]
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(
            [e["playing"] for e in self.events if e["event"] == "error_notice"],
            [True, False],
        )
        self.assertTrue(self.has("answer", "error"))
        self.assertEqual(host.writes[0][1], PCM)
        self.assertEqual(turn.text, "")
        self.assertEqual(voice.text, [])
        self.assertEqual(self.events[-1]["outcome"], "answer_error")
        self.assertNotIn("private provider detail", str(self.events))

    def test_error_notice_space_or_new_activation_cancels_without_replaying(
        self,
    ) -> None:
        """Given a streaming reply with observable text and device output,
        When space or a new activation interrupts an error notice,
        Then the clip stops without replay.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L273-L292
        """
        for action in ("space", "new"):
            with self.subTest(action=action):
                self.events.clear()
                runtime, host, _, _ = self.create(
                    host=FakeHost(auto_drain=False), answers=self.failing_answers()
                )
                runtime.error_clip = self.bank().clips[0]
                turn = self.turn()
                runtime.start(turn)
                self.assertTrue(wait_until(lambda: self.has("error_notice")))
                output_id = host.active
                if action == "space":
                    runtime.stop_voice()
                    self.assertTrue(wait_until(lambda: self.has("_response_complete")))
                else:
                    runtime.start(self.turn(2))
                    self.assertTrue(wait_until(lambda: turn.cancelled))
                self.assertTrue(wait_until(lambda: output_id in host.cancels))
                self.assertEqual(
                    sum(
                        e["event"] == "error_notice"
                        and e.get("playing")
                        and e["id"] == 1
                        for e in self.events
                    ),
                    1,
                )
                runtime.close()

    def test_voice_failure_uses_local_notice_without_retrying_tts(self) -> None:
        """Given a streaming reply with observable text and device output,
        When synthesis fails,
        Then the local error notice plays without another TTS request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L294-L302
        """
        runtime, _, _, _ = self.create(voice=Voice(error=True))
        runtime.error_clip = self.bank().clips[0]
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))
        self.assertTrue(self.has("error_notice"))
        self.assertEqual(self.events[-1]["outcome"], "voice_error")

    def test_disabled_or_suppressed_voice_does_not_play_error_notice(self) -> None:
        """Given a streaming reply with observable text and device output,
        When voice is disabled or already suppressed,
        Then the error notice stays silent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L304-L318
        """
        for mode in ("disabled", "suppressed"):
            self.events.clear()
            runtime, host, _, _ = self.create(answers=self.failing_answers())
            runtime.error_clip = self.bank().clips[0]
            turn = self.turn()
            if mode == "disabled":
                runtime.voice = None
            else:
                turn.suppressed = True
            runtime.start(turn)
            self.assertTrue(wait_until(lambda: self.has("_response_complete")))
            self.assertFalse(host.writes)
            self.assertFalse(self.has("error_notice"))
            runtime.close()

    def test_farewell_ignores_stale_requests_and_space_cancels_playback(self) -> None:
        """Given a streaming reply with observable text and device output,
        When a stale farewell or stop request arrives,
        Then stale audio cannot start and space stops current playback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L320-L330
        """
        clip = dict(self.bank().clips[0], purpose="farewell")
        runtime, host, _, _ = self.create(
            host=FakeHost(auto_drain=False), bank=WaitingAudioBank([clip])
        )
        runtime.farewell(1, lambda: False)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), runtime.loop).result(1)
        self.assertFalse(host.begins)
        runtime.farewell(1, lambda: True)
        self.assertTrue(wait_until(lambda: self.has("farewell_started")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: bool(host.cancels)))
        self.assertFalse(self.has("_response_complete"))

    def test_farewell_uses_pending_group_after_clarification(self) -> None:
        """Given a streaming reply with observable text and device output,
        When a clarification ends the turn,
        Then the farewell comes from the pending-response group.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline.py#L332-L340
        """
        base = self.bank().clips[0]
        answered = dict(
            base,
            id="answered",
            purpose="farewell",
            outcome="answered",
            label="Então é isso.",
        )
        pending = dict(
            base,
            id="pending",
            purpose="farewell",
            outcome="incomplete",
            label="Falta um detalhe.",
        )
        runtime, _, _, _ = self.create(bank=WaitingAudioBank([answered, pending]))
        runtime.farewell(1, lambda: True, kind="incomplete")
        self.assertTrue(wait_until(lambda: self.has("voice", "done")))
        message = next(
            e["message"] for e in self.events if e["event"] == "farewell_started"
        )
        self.assertEqual(message, "Falta um detalhe.")
