"""Behavior tests for transcription."""

from tests.support.recognition import SILENCE, VOICE
from tests.support.transcriber import FlowFixture


class FlowTests(FlowFixture):
    def test_identification_gets_finished_voice_once_without_initial_wait_or_long_tail(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When capture finishes after speech,
        Then one trimmed voiced recording reaches identity without the initial wait or long tail.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L122-L136
        """
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, SILENCE * 100)
        worker.feed(2, VOICE * 20)
        self.assertFalse(clips)
        worker.feed(3, SILENCE * 32)
        self.assertEqual(clips, [(1, SILENCE * 10 + VOICE * 20 + SILENCE * 5)])
        self.assertTrue(api.streams[0].finished)
        api.streams[0].callback({"kind": "done", "text": "Uma pergunta"})
        worker.poll()
        self.assertEqual(len(clips), 1)
        self.assertEqual(events[-1]["phase"], "done")

    def test_identification_does_not_receive_silence_or_disconnected_partial_voice(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When activation stays silent or input disconnects mid-utterance,
        Then incomplete audio does not reach identification.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L138-L148
        """
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, SILENCE * 157)
        self.assertFalse(clips)
        worker.start(2, 1)
        worker.feed(2, VOICE * 20)
        worker.input_lost()
        self.assertFalse(clips)

    def test_identification_callback_failure_does_not_abort_google_transcription(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When the identification callback raises,
        Then Google transcription still completes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L150-L164
        """
        worker, api, events, clock = self.make_transcriber()

        def broken_callback(request_id, pcm):
            raise RuntimeError("conteúdo interno que não deve aparecer")

        worker.audio_ready = broken_callback
        worker.start(1, 0)
        worker.feed(1, VOICE * 20 + SILENCE * 32)
        self.assertTrue(api.streams[0].finished)
        failure = next(e for e in events if e["event"] == "speaker")
        self.assertEqual(failure["phase"], "error")
        self.assertNotIn("conteúdo interno", failure["message"])
        api.streams[0].callback({"kind": "done", "text": "Texto preservado"})
        worker.poll()
        self.assertEqual(events[-1]["text"], "Texto preservado")
        self.assertEqual(events[-1]["phase"], "done")

    def test_legacy_early_final_still_delivers_voice_for_identification(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When a legacy recognizer finalizes early,
        Then voiced audio still reaches identification.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L166-L174
        """
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, VOICE * 20)
        api.streams[0].callback({"kind": "done", "text": "Uma pergunta"})
        worker.poll()
        self.assertEqual(clips, [(1, VOICE * 20)])

    def test_input_loss_discards_incomplete_command_and_history_and_ignores_late_cloud_result(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When input disappears before completion,
        Then capture and preroll are discarded and old cloud results ignored.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L176-L195
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({"kind": "partial", "text": "Acenda a"})
        worker.poll()
        worker.input_lost()
        self.assertTrue(stream.cancelled)
        self.assertFalse(worker.busy)
        self.assertFalse(worker.history)
        self.assertEqual(events[-1]["phase"], "error")
        self.assertIn("desconectou", events[-1]["message"])
        stream.callback({"kind": "done", "text": "Acenda a luz"})
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        worker.feed(2, SILENCE)
        self.assertTrue(worker.start(2, 2))
        self.assertEqual(len(api.streams), 1)
        worker.close()

    def test_silence_beeps_at_half_time_without_changing_capture_or_deadline(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When silence reaches the warning midpoint,
        Then one cue is emitted without shifting the deadline or changing capture.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L207-L227
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({"kind": "streaming"})
        worker.poll()
        deadline = worker.progress_deadline
        clock[0] = 0.480
        worker.feed(2, SILENCE * 15)
        self.assertFalse(self.beeps(events))
        clock[0] = 0.512
        worker.feed(3, SILENCE)
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]["id"], 1)
        self.assertEqual(self.beeps(events)[0]["reason"], "Pausa sem fala · 512ms")
        self.assertEqual(worker.capture.silence_ms, 512)
        self.assertEqual(worker.progress_deadline, deadline)
        self.assertFalse(worker.capture.done)
        self.assertFalse(api.streams[0].finished)
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)

    def test_text_warning_at_one_second_and_no_beep_when_capture_ends(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When one second passes without new text or capture already ended,
        Then active capture warns and a finished capture stays silent.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L229-L247
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({"kind": "streaming"})
        worker.poll()
        clock[0] = 0.999
        worker.poll()
        self.assertFalse(self.beeps(events))
        clock[0] = 1
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]["reason"], "Sem texto novo · 1000ms")
        clock[0] = 2
        worker.poll()
        self.assertTrue(worker.capture.done)
        clock[0] = 4
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)

    def test_both_midpoints_at_once_produce_only_one_beep(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When two midpoint warnings coincide,
        Then only one beep is emitted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L249-L259
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({"kind": "streaming"})
        worker.poll()
        clock[0] = 1
        worker.feed(2, SILENCE * 16)
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]["reason"], "Sem fala/texto: 512/1000ms")

    def test_silence_then_unrecognized_voice_suppresses_second_beep_and_rearms_after_3500_ms(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When silence precedes unrecognized speech,
        Then duplicate beeps are suppressed until the 3500 ms cooldown expires.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L261-L289
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({"kind": "streaming"})
        worker.poll()
        clock[0] = 0.512
        worker.feed(2, SILENCE * 16)
        first_beep = clock[0]
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = 0.6
        worker.feed(3, VOICE * 3)  # Sound resumed without producing words.
        clock[0] = 1
        worker.poll()  # At half the transcript timeout, the cue must still be silent.
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = 1.5
        stream.callback({"kind": "partial", "text": "Acenda"})
        worker.poll()
        clock[0] = 3
        stream.callback({"kind": "partial", "text": "Acenda a luz"})
        worker.poll()
        clock[0] = first_beep + 3.499
        worker.feed(4, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = first_beep + 3.5
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 2)
        self.assertFalse(worker.capture.done)
