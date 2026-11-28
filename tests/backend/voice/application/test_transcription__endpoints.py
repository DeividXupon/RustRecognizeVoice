"""Behavior tests for transcription."""

from unittest.mock import Mock
from tests.support.recognition import SILENCE, VOICE, NOISE
from tests.support.transcriber import FlowFixture


class FlowTests(FlowFixture):
    def test_beep_cooldown_survives_activation_change_and_does_not_queue_old_warnings(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When activation changes during beep cooldown,
        Then the cooldown survives and old warnings never queue.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L291-L311
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        clock[0] = 0.512
        worker.feed(2, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        worker.close()
        worker.start(2, 2)
        clock[0] = 0.6
        worker.feed(3, VOICE * 3)
        clock[0] = 1.2
        worker.feed(4, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        worker.feed(5, VOICE * 3)
        clock[0] = 5
        worker.poll()  # A stale warning must leave the queue when the pause ends.
        self.assertEqual(len(self.beeps(events)), 1)
        worker.feed(6, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 2)
        self.assertEqual(self.beeps(events)[-1]["id"], 2)

    def test_idle_stream_ends_at_two_seconds_even_before_first_text_or_during_strong_voice(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When no new text arrives for two seconds,
        Then the idle stream ends even before first text or during loud speech.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L313-L347
        """
        for initial_text in ("", "Acenda a luz"):
            with self.subTest(initial_text=initial_text):
                worker, api, events, clock = self.make_transcriber()
                worker.start(1, 0)
                worker.feed(1, VOICE * 6)
                stream = api.streams[0]
                clock[0] = (
                    4  # Pending authentication and connection must not start the deadline.
                )
                worker.poll()
                self.assertFalse(worker.capture.done)
                stream.callback({"kind": "streaming"})
                if initial_text:
                    stream.callback({"kind": "partial", "text": initial_text})
                worker.poll()
                clock[0] = 5.999
                worker.feed(2, VOICE * 10)
                worker.poll()
                self.assertFalse(worker.capture.done)
                clock[0] = 6
                worker.poll()
                self.assertTrue(worker.capture.done)
                self.assertEqual(worker.capture.reason, "words")
                self.assertEqual(worker.capture.silence_ms, 0)
                self.assertTrue(stream.finished)
                self.assertFalse(stream.cancelled)
                self.assertEqual(events[-1]["phase"], "transcribing")
                self.assertIn("2 s", events[-1]["message"])
                sent = bytes(stream.audio)
                worker.feed(3, VOICE * 5)
                self.assertEqual(bytes(stream.audio), sent)
                # Close the send side while waiting for the final result.
                stream.callback({"kind": "done", "text": "Acenda a luz."})
                worker.poll()
                self.assertFalse(worker.busy)
                self.assertEqual(events[-1]["text"], "Acenda a luz.")

    def test_duplicate_empty_and_punctuation_only_results_do_not_extend_stream(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When partial results repeat or change only punctuation,
        Then the progress deadline remains unchanged.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L349-L366
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, NOISE * 6)
        stream = api.streams[0]
        stream.callback({"kind": "streaming"})
        stream.callback({"kind": "partial", "text": "Acenda a luz"})
        worker.poll()
        for timestamp, text in [
            (0.2, "Acenda a luz"),
            (0.5, ""),
            (1.9, "ACENDA A LUZ."),
        ]:
            clock[0] = timestamp
            stream.callback(
                {
                    "kind": "partial",
                    "text": text,
                    "word_end_ms": 9999,
                    "result_end_ms": 9999,
                }
            )
            worker.poll()
            self.assertFalse(worker.capture.done)
        clock[0] = 2
        worker.poll()
        self.assertTrue(worker.capture.done)
        self.assertEqual(worker.capture.reason, "words")

    def test_new_words_restart_two_seconds_but_late_results_cannot_reopen_capture(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When new words arrive before or after completion,
        Then new words renew the active deadline but cannot reopen finished capture.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L368-L398
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({"kind": "streaming"})
        stream.callback({"kind": "partial", "text": "Acenda"})
        worker.poll()
        clock[0] = 0.75
        stream.callback({"kind": "partial", "text": "Acenda a luz"})
        worker.poll()
        clock[0] = 2.749
        worker.poll()
        self.assertFalse(worker.capture.done)
        clock[0] = 2.75
        worker.poll()
        self.assertTrue(worker.capture.done)
        deadline = worker.deadline
        clock[0] = 3
        stream.callback({"kind": "partial", "text": "Acenda a luz da sala"})
        stream.callback({"kind": "streaming"})
        worker.poll()
        self.assertEqual(worker.deadline, deadline)
        self.assertIsNone(worker.progress_deadline)
        self.assertEqual(events[-1]["phase"], "transcribing")
        stream.callback({"kind": "done", "text": "Acenda a luz da sala."})
        worker.poll()
        self.assertEqual(events[-1]["text"], "Acenda a luz da sala.")
        self.assertTrue(worker.start(2, worker.last_sequence))
        self.assertIsNone(worker.progress_deadline)
        self.assertEqual(worker.words, ())

    def test_streams_before_the_end_but_only_after_activation_and_confirmation(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When voiced audio follows activation,
        Then streaming begins after speech confirmation and before the endpoint.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L400-L423
        """
        worker, api, events, _ = self.make_transcriber()
        worker.feed(1, SILENCE * 3)
        worker.feed(2, VOICE)
        worker.start(1, after_frame=1)
        self.assertFalse(api.streams)
        worker.feed(3, VOICE * 2)
        stream = api.streams[0]
        self.assertEqual(stream.audio, VOICE * 3)
        self.assertFalse(stream.finished)
        stream.callback(
            {
                "kind": "partial",
                "text": "Acenda a luz",
                "word_end_ms": 96,
                "result_end_ms": 96,
            }
        )
        worker.poll()
        self.assertEqual(events[-1]["text"], "Acenda a luz")
        self.assertEqual(events[-1]["phase"], "capturing")
        worker.feed(4, SILENCE * 32)
        self.assertTrue(stream.finished)
        self.assertTrue(worker.busy)
        stream.callback({"kind": "done", "text": "Acenda a luz."})
        worker.poll()
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]["text"], "Acenda a luz.")
        self.assertEqual(events[-1]["phase"], "done")
        self.assertTrue(stream.cancelled)

    def test_silent_activation_and_isolated_click_never_open_cloud_stream(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When a silent activation contains an isolated click,
        Then no cloud stream opens.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L425-L434
        """
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, SILENCE * 10 + VOICE + SILENCE * 36)
        self.assertTrue(worker.busy)
        self.assertFalse(api.streams)
        worker.feed(2, SILENCE * 110)
        self.assertFalse(worker.busy)
        self.assertFalse(api.streams)
        self.assertEqual(events[-1]["phase"], "done")

    def test_late_first_word_survives_five_second_boundary_with_bounded_preroll(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When a word begins near the five-second onset limit,
        Then bounded preroll preserves the confirmed word.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L436-L466
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, SILENCE * 156)
        clock[0] = 4.992
        worker.poll()
        self.assertTrue(worker.busy)
        self.assertFalse(worker.capture.done)
        self.assertIsNone(worker.progress_deadline)
        self.assertFalse(api.streams)
        self.assertFalse(self.beeps(events))
        worker.feed(
            2, VOICE
        )  # A first phoneme near the deadline still has time for confirmation.
        self.assertFalse(worker.capture.done)
        self.assertFalse(api.streams)
        worker.feed(3, VOICE * 2)
        self.assertEqual(worker.capture.first_voice_ms, 4992)
        stream = api.streams[0]
        self.assertEqual(stream.audio, SILENCE * 10 + VOICE * 3)
        self.assertLess(
            len(stream.audio), 16000 * 2
        )  # Fits in the four-second network queue.
        self.assertFalse(worker.capture.done)
        stream.callback({"kind": "streaming"})
        worker.poll()
        self.assertEqual(worker.progress_deadline, clock[0] + 2)
        worker.feed(4, SILENCE * 31)
        self.assertFalse(stream.finished)
        worker.feed(5, SILENCE)
        self.assertTrue(stream.finished)  # The silence after speech remains one second.
        stream.callback({"kind": "done", "text": "Acenda a luz."})
        worker.poll()
        self.assertEqual(events[-1]["text"], "Acenda a luz.")
        self.assertFalse(worker.busy)

    def test_server_timeout_stops_capture_and_still_accepts_final_results(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When the server times out during capture,
        Then capture stops and the outstanding final result can still arrive.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L468-L482
        """
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 5)
        stream = api.streams[0]
        stream.callback({"kind": "endpoint"})
        worker.poll()
        self.assertTrue(worker.capture.done)
        self.assertEqual(events[-1]["phase"], "transcribing")
        sent = bytes(stream.audio)
        worker.feed(2, VOICE * 5)
        self.assertEqual(bytes(stream.audio), sent)
        stream.callback({"kind": "done", "text": "Luz."})
        worker.poll()
        self.assertEqual(events[-1]["text"], "Luz.")

    def test_final_response_timeout_releases_activation_and_ignores_old_callbacks(
        self,
    ) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When the final response deadline expires,
        Then the activation is released and obsolete callbacks are ignored.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L484-L500
        """
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 5 + SILENCE * 32)
        old = api.streams[0]
        self.assertFalse(worker.start(2, 1))
        worker.feed(2, SILENCE)
        clock[0] = 11
        worker.poll()
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]["phase"], "error")
        self.assertTrue(old.cancelled)
        self.assertTrue(worker.start(2, 2))
        old.callback({"kind": "done", "text": "Resposta antiga"})
        worker.poll()
        self.assertEqual(worker.request_id, 2)
        self.assertEqual(events[-1]["text"], "")

    def test_backpressure_becomes_visible_error_and_next_activation_works(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When the recognition queue overflows,
        Then the failure is visible and a fresh activation remains usable.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L502-L511
        """
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 3)
        api.streams[0].send = Mock(
            side_effect=RuntimeError("A conexão não acompanhou o áudio.")
        )
        worker.feed(2, VOICE * 3)
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]["phase"], "error")
        self.assertTrue(api.streams[0].cancelled)
        self.assertTrue(worker.start(2, 2))

    def test_stale_activation_and_shutdown_never_upload_other_audio(self) -> None:
        """Given an activated command transcriber with a controlled recognizer,
        When an obsolete activation or shutdown receives samples,
        Then it cannot upload another turn's audio.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_transcription.py#L513-L524
        """
        worker, api, events, _ = self.make_transcriber()
        for sequence in range(1, 60):
            worker.feed(sequence, SILENCE)
        self.assertFalse(worker.start(1, 1))
        self.assertEqual(events[-1]["phase"], "error")
        self.assertFalse(api.streams)
        worker.start(2, 59)
        worker.feed(60, VOICE * 3)
        worker.close()
        self.assertFalse(worker.busy)
        self.assertTrue(api.streams[0].cancelled)
