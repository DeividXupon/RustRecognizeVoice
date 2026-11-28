import math
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from xupon.voice_interaction.capture.smart_turn import SmartTurn, TurnDetectorWorker
from test_transcription import FakeApi, SILENCE, VOICE, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from xupon.adapters.stt.google.recognizer import GoogleSpeech, SpeechStream


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.005)
    return predicate()


class ModelTests(unittest.TestCase):
    def test_real_pinned_onnx_runs_cpu_without_changing_pcm(self):
        detector = SmartTurn()
        self.assertEqual(detector.session.get_providers(), ["CPUExecutionProvider"])
        pcm = bytes(16000 * 2)
        probability = detector.probability(pcm)
        self.assertTrue(math.isfinite(probability))
        self.assertGreaterEqual(probability, 0)
        self.assertLessEqual(probability, 1)
        self.assertEqual(pcm, bytes(16000 * 2))
        for malformed in (b"", b"\x00"):
            with self.assertRaises(ValueError):
                detector.probability(malformed)

    def test_missing_or_modified_model_has_public_fallback_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"test.onnx"
            with self.assertRaisesRegex(RuntimeError, "pausa de 1 s"):
                SmartTurn(path)
            path.write_bytes(b"not an ONNX model")
            with self.assertRaisesRegex(RuntimeError, "inválido"):
                SmartTurn(path)


class DetectorWorkerTests(unittest.TestCase):
    def test_slow_inference_does_not_block_producer_and_only_latest_pending_survives(self):
        entered, release = threading.Event(), threading.Event()
        calls = []
        def probability(pcm):
            calls.append(pcm)
            if pcm == b"first":
                entered.set()
                release.wait(2)
            return .7
        worker = TurnDetectorWorker(Mock(probability=probability))
        try:
            self.assertTrue(worker.submit(1, b"first"))
            self.assertTrue(entered.wait(1))
            self.assertTrue(worker.submit(2, b"replaced"))
            self.assertTrue(worker.submit(3, b"latest"))
            self.assertEqual(worker.jobs.qsize(), 1)
            release.set()
            self.assertTrue(wait_until(lambda: len(calls) == 2))
            result = None
            def completed():
                nonlocal result
                result = worker.poll()
                return result is not None and result["token"] == 3
            self.assertTrue(wait_until(completed))
            self.assertEqual(calls, [b"first", b"latest"])
        finally:
            release.set()
            worker.close()

    def test_reset_discards_inflight_decision_and_shutdown_rejects_new_work(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def probability(pcm):
            entered.set()
            release.wait(2)
            finished.set()
            return .99
        worker = TurnDetectorWorker(Mock(probability=probability))
        try:
            worker.submit((1, 1), b"old")
            self.assertTrue(entered.wait(1))
            worker.reset()
            release.set()
            self.assertTrue(finished.wait(1))
            worker.close()
            self.assertIsNone(worker.poll())
            self.assertFalse(worker.submit((2, 1), b"after shutdown"))
        finally:
            release.set()
            worker.close()


class SmartFlowTests(unittest.TestCase):
    def create(self, detector=None):
        api, events, clock = FakeApi(), [], [0.0]
        detector = detector or Mock(probability=Mock(return_value=.99))
        worker = CommandTranscriber(api, lambda event, **fields: events.append(dict(event=event, **fields)),
                                    capture, clock=lambda: clock[0], smart_turn=True, turn_detector=detector)
        self.addCleanup(worker.shutdown)
        worker.start(1, 0)
        return worker, api, events, clock, detector

    def test_complete_thought_finishes_after_half_second_without_waiting_for_google_endpoint(self):
        worker, api, events, _, detector = self.create()
        worker.feed(1, VOICE * 6)
        worker.feed(2, SILENCE * 15)
        detector.probability.assert_not_called()
        worker.feed(3, SILENCE)
        def done():
            worker.poll()
            return worker.capture.done
        self.assertTrue(wait_until(done))
        self.assertEqual(worker.capture.reason, "semantic")
        self.assertEqual(worker.capture.silence_ms, 512)
        self.assertTrue(api.streams[0].finished)
        self.assertEqual(events[-1]["phase"], "transcribing")
        self.assertEqual(len(worker.endpoint_metrics), 1)
        api.streams[0].callback(dict(kind="done", text="Acenda a luz."))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "done")
        self.assertEqual(events[-1]["endpoint_reason"], "semantic")

    def test_incomplete_thought_waits_up_to_2500ms_without_cutting_new_word(self):
        worker, api, _, _, detector = self.create(Mock(probability=Mock(return_value=.1)))
        worker.feed(1, VOICE * 6 + SILENCE * 16)
        self.assertTrue(wait_until(lambda: not worker.turn_detector.results.empty()))
        worker.poll()
        self.assertFalse(worker.capture.done)
        worker.feed(2, SILENCE * 62)
        self.assertEqual(worker.capture.silence_ms, 2496)
        self.assertFalse(worker.capture.done)
        worker.feed(3, VOICE)
        self.assertFalse(worker.capture.done)
        worker.feed(4, VOICE * 2)
        self.assertEqual(worker.capture.silence_ms, 0)
        worker.feed(5, SILENCE * 79)
        self.assertTrue(worker.capture.done)
        self.assertGreaterEqual(worker.capture.silence_ms, 2500)
        self.assertTrue(api.streams[0].finished)

    def test_resumed_speech_invalidates_slow_positive_result_before_confirmation(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def probability(pcm):
            entered.set()
            release.wait(2)
            finished.set()
            return .99
        worker, api, _, _, _ = self.create(Mock(probability=probability))
        try:
            worker.feed(1, VOICE * 6 + SILENCE * 16)
            self.assertTrue(entered.wait(1))
            worker.feed(2, VOICE)  # Um fonema basta para invalidar a pausa anterior.
            release.set()
            self.assertTrue(finished.wait(1))
            worker.poll()
            self.assertFalse(worker.capture.done)
            self.assertFalse(api.streams[0].finished)
            worker.feed(3, VOICE * 2)
            worker.poll()
            self.assertEqual(worker.capture.silence_ms, 0)
            self.assertFalse(worker.capture.done)
        finally:
            release.set()

    def test_two_seconds_without_text_warns_but_ten_seconds_is_connection_error(self):
        worker, api, events, clock, _ = self.create()
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback(dict(kind="streaming"))
        worker.poll()
        clock[0] = 2
        worker.feed(2, VOICE * 6)
        worker.poll()
        self.assertFalse(worker.capture.done)
        self.assertFalse(stream.finished)
        self.assertIn("continuo ouvindo", events[-1]["message"])
        clock[0] = 9.99
        worker.poll()
        self.assertTrue(worker.busy)
        clock[0] = 10
        worker.poll()
        self.assertFalse(worker.busy)
        self.assertTrue(stream.cancelled)
        self.assertEqual(events[-1]["phase"], "error")
        self.assertIn("10 s", events[-1]["message"])

    def test_new_words_clear_warning_but_duplicate_text_does_not_extend_timeout(self):
        worker, api, events, clock, _ = self.create()
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback(dict(kind="streaming"))
        worker.poll()
        clock[0] = 2
        worker.poll()
        self.assertTrue(worker.progress_warned)
        clock[0] = 3
        stream.callback(dict(kind="partial", text="Acenda a luz"))
        worker.poll()
        self.assertFalse(worker.progress_warned)
        clock[0] = 11
        stream.callback(dict(kind="partial", text="ACENDA A LUZ."))
        worker.poll()
        self.assertTrue(worker.busy)
        self.assertEqual(worker.progress_started, 3)
        clock[0] = 13
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")

    def test_cloud_endpoint_and_final_segments_do_not_finish_local_turn(self):
        worker, api, events, _, _ = self.create()
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback(dict(kind="partial", text="Quero saber"))
        stream.callback(dict(kind="endpoint"))
        worker.poll()
        self.assertFalse(worker.capture.done)
        self.assertFalse(stream.finished)
        stream.callback(dict(kind="done", text="Quero saber"))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertNotEqual(events[-1]["text"], "Quero saber")

    def test_runtime_model_failure_falls_back_without_leaking_error_or_sticking_capture(self):
        worker, api, events, _, _ = self.create(Mock(probability=Mock(side_effect=ValueError("private detail"))))
        worker.feed(1, VOICE * 6 + SILENCE * 16)
        self.assertTrue(wait_until(lambda: not worker.turn_detector.results.empty()))
        worker.poll()
        self.assertIsNone(worker.turn_detector)
        self.assertIn("pausa de 1 s", worker.turn_detector_issue)
        self.assertNotIn("private detail", worker.turn_detector_issue)
        worker.feed(2, SILENCE * 16)
        self.assertTrue(worker.capture.done)
        self.assertTrue(api.streams[0].finished)

    @patch("xupon.voice_interaction.capture.smart_turn.SmartTurn", side_effect=RuntimeError("Modelo ausente; usando pausa de 1 s."))
    def test_missing_model_fallback_is_visible_and_silent_activation_never_uploads(self, model):
        api, events = FakeApi(), []
        worker = CommandTranscriber(api, lambda event, **fields: events.append(fields), capture, smart_turn=True)
        self.addCleanup(worker.shutdown)
        worker.start(1, 0)
        self.assertIn("pausa de 1 s", events[-1]["message"])
        worker.feed(1, SILENCE * 157)
        self.assertFalse(worker.busy)
        self.assertFalse(api.streams)
        worker.start(2, 1)
        worker.feed(2, VOICE * 6 + SILENCE * 32)
        self.assertTrue(worker.capture.done)
        self.assertEqual(worker.capture.silence_ms, 1024)

    @patch("xupon.adapters.auth.google.credentials.get_google_auth")
    def test_google_timeout_cannot_preempt_smart_turn_pause(self, auth):
        auth.return_value.access_token.return_value = "test-token"
        api = GoogleSpeech("xupon-test-project", smart_turn=True)
        config = api.config()
        self.assertTrue(config.interim_results)
        self.assertTrue(config.enable_voice_activity_events)
        self.assertFalse(type(config).pb(config).voice_activity_timeout.HasField("speech_end_timeout"))
        self.assertFalse(config.single_utterance)


if __name__ == "__main__":
    unittest.main()
