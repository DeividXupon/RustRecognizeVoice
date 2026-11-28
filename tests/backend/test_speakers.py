import io
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch
import wave

import requests

from xupon.features.people.identification import SpeakerWorker
from xupon.adapters.speaker_identification.elevenlabs.identifier import (MAX_PCM_BYTES, TRANSCRIBE_URL, SpeakerCancelled,
                      SpeakerError, SpeakerIdentifier, classify_speaker,
                      load_speaker_config, result)


PCM = b"\x01\x00" * 16000
CONFIG = {"enabled": True, "speaker_ids": ["locutor-teste"]}


def transcript(*ids):
    return {"words": [{"type": "word", "text": "Olá", "speaker_id": value} for value in ids]}


def response(mock, payload=None, status=200):
    http = mock.return_value.__enter__.return_value
    http.status_code = status
    http.iter_content.return_value = [json.dumps(payload if payload is not None else transcript("locutor-teste")).encode()]
    return http


def wait_until(check):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.005)
    return bool(check())


class IdentityTests(unittest.TestCase):
    def test_only_exact_registered_id_is_known(self):
        self.assertEqual(classify_speaker(transcript("locutor-teste"), {"locutor-teste"}),
                         result("known", "locutor-teste"))
        self.assertEqual(classify_speaker(transcript("LOCUTOR-TESTE"), {"locutor-teste"}),
                         result("unknown", "LOCUTOR-TESTE"))
        self.assertEqual(classify_speaker(transcript("speaker_0"), {"locutor-teste", "speaker_0"}),
                         result("unknown", "speaker_0"))

    def test_two_speakers_do_not_impersonate_the_registered_person(self):
        value = classify_speaker(transcript("locutor-teste", "speaker_1"), {"locutor-teste"})
        self.assertEqual(value["phase"], "error")
        self.assertEqual(value["speaker_id"], "")
        self.assertIn("Mais de um locutor", value["message"])

    def test_spacing_and_audio_events_do_not_create_a_second_identity(self):
        payload = transcript("locutor-teste")
        payload["words"].extend([{"type": "spacing", "text": " ", "speaker_id": "speaker_1"},
                                 {"type": "audio_event", "text": "(laughing)", "speaker_id": "speaker_1"}])
        self.assertEqual(classify_speaker(payload, {"locutor-teste"})["phase"], "known")

    def test_no_speech_is_not_an_unknown_person(self):
        self.assertEqual(classify_speaker({"words": []}, {"locutor-teste"})["phase"], "idle")

    def test_missing_or_malformed_ids_are_errors(self):
        for payload in ({}, {"words": "secret"}, {"words": [None]}, transcript(None),
                        transcript(""), transcript("bad\x1bid"), transcript("x" * 129),
                        transcript("locutor-teste", None),
                        {"words": [{"type": "word", "text": None, "speaker_id": "locutor-teste"}]}):
            with self.subTest(payload=payload), self.assertRaises(SpeakerError):
                classify_speaker(payload, {"locutor-teste"})

    def test_config_rejects_anonymous_ids_and_terminal_control_characters(self):
        for config in (None, [], {}, {"enabled": 1, "speaker_ids": []},
                       {**CONFIG, "speaker_ids": "locutor-teste"},
                       {**CONFIG, "speaker_ids": ["speaker_0"]},
                       {**CONFIG, "speaker_ids": ["id\n"]},
                       {**CONFIG, "model": "other"}):
            with patch("xupon.adapters.speaker_identification.elevenlabs.identifier.Path.read_text", return_value=json.dumps(config)), self.assertRaises(SpeakerError):
                load_speaker_config()
        with patch("xupon.adapters.speaker_identification.elevenlabs.identifier.Path.read_text", return_value=json.dumps(CONFIG)):
            self.assertEqual(load_speaker_config(), CONFIG)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.auth = patch("xupon.adapters.speaker_identification.elevenlabs.identifier.load_api_key", return_value="private-key").start()
        self.config = patch("xupon.adapters.speaker_identification.elevenlabs.identifier.credential_location", return_value={}).start()
        self.get = patch("xupon.adapters.speaker_identification.elevenlabs.identifier.requests.get").start()
        self.post = patch("xupon.adapters.speaker_identification.elevenlabs.identifier.requests.post").start()
        self.addCleanup(patch.stopall)
        self.api = SpeakerIdentifier(config_loader=lambda: CONFIG)

    def test_posts_original_pcm_in_mono_16khz_wav_with_library_enabled(self):
        response(self.post)
        self.assertEqual(self.api.identify(PCM), result("known", "locutor-teste"))
        args = self.post.call_args
        self.assertEqual(args.args, (TRANSCRIBE_URL,))
        self.assertEqual(args.kwargs["headers"], {"xi-api-key": "private-key"})
        self.assertEqual(args.kwargs["data"]["diarize"], "true")
        self.assertEqual(args.kwargs["data"]["use_speaker_library"], "true")
        self.assertEqual(args.kwargs["data"]["model_id"], "scribe_v2")
        self.assertEqual(args.kwargs["data"]["language_code"], "pt")
        self.assertFalse(args.kwargs["allow_redirects"])
        self.assertTrue(args.kwargs["stream"])
        self.assertEqual(args.kwargs["timeout"], (5, 20))
        with wave.open(io.BytesIO(args.kwargs["files"]["file"][1]), "rb") as reader:
            self.assertEqual((reader.getnchannels(), reader.getsampwidth(), reader.getframerate()), (1, 2, 16000))
            self.assertEqual(reader.readframes(reader.getnframes()), PCM)
        self.get.assert_not_called()
        self.post.assert_called_once()

    def test_silent_short_invalid_disabled_audio_never_authenticates_or_bills(self):
        for pcm in (b"", b"\x00\x00" * 16000, b"\x01\x00" * 100):
            self.assertEqual(self.api.identify(pcm)["phase"], "idle")
        for pcm in (b"\x01", PCM * (MAX_PCM_BYTES // len(PCM) + 1), "not-pcm"):
            self.assertEqual(self.api.identify(pcm)["phase"], "error")
        self.api.config_loader = lambda: {**CONFIG, "enabled": False}
        self.assertEqual(self.api.identify(PCM)["phase"], "idle")
        self.auth.assert_not_called()
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_api_errors_are_not_unknown_and_never_print_payload_or_retry(self):
        for status in (302, 400, 401, 402, 403, 404, 422, 429, 500):
            with self.subTest(status=status):
                self.post.reset_mock()
                http = response(self.post, {"secret": "private-key"}, status)
                value = self.api.identify(PCM)
                self.assertEqual(value["phase"], "error")
                self.assertNotIn("private-key", str(value))
                self.assertEqual(value["speaker_id"], "")
                http.iter_content.assert_not_called()
                self.post.assert_called_once()
        for error in (requests.Timeout("private-key"), requests.ConnectionError("private-key")):
            self.post.side_effect = error
            value = self.api.identify(PCM)
            self.assertEqual(value["phase"], "error")
            self.assertNotIn("private-key", str(value))

    def test_invalid_and_oversized_response_do_not_become_unknown(self):
        http = response(self.post)
        for body in (b"not-json private-key", b"[]", b'{}'):
            http.iter_content.return_value = [body]
            value = self.api.identify(PCM)
            self.assertEqual(value["phase"], "error")
            self.assertNotIn("private-key", str(value))
        http.iter_content.return_value = [b"{}", b"{}"]
        with patch("xupon.adapters.speaker_identification.elevenlabs.identifier.MAX_RESPONSE_BYTES", 3):
            self.assertEqual(self.api.identify(PCM)["phase"], "error")

    def test_no_configured_ids_never_authenticates_or_transcribes(self):
        self.api = SpeakerIdentifier(config_loader=lambda: {**CONFIG, "speaker_ids": []})
        self.assertEqual(self.api.identify(PCM)["phase"], "error")
        self.auth.assert_not_called()
        self.get.assert_not_called()
        self.post.assert_not_called()

    def test_cancel_before_auth_and_during_transfer(self):
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(SpeakerCancelled):
            self.api.identify(PCM, cancelled)
        self.auth.assert_not_called()
        cancelled.clear()
        http = response(self.post)
        def chunks(**_kwargs):
            cancelled.set()
            yield json.dumps(transcript("locutor-teste")).encode()
        http.iter_content.side_effect = chunks
        with self.assertRaises(SpeakerCancelled):
            self.api.identify(PCM, cancelled)
        self.post.return_value.__exit__.assert_called_once()


class WorkerTests(unittest.TestCase):
    def test_emits_only_through_poll_and_start_never_blocks_on_network(self):
        events = []
        release = threading.Event()
        entered = threading.Event()
        def identify(pcm, cancelled):
            entered.set()
            release.wait(2)
            return result("known", "locutor-teste")
        worker = SpeakerWorker(Mock(identify=identify), lambda kind, **fields: events.append((kind, fields)))
        self.addCleanup(worker.close)
        try:
            start = time.monotonic()
            worker.start(1, PCM)
            self.assertLess(time.monotonic() - start, .1)
            self.assertTrue(entered.wait(1))
            self.assertEqual(events[0][1]["phase"], "identifying")
            release.set()
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            self.assertEqual(len(events), 1)
            worker.poll()
            self.assertEqual(events[-1], ("speaker", {"id": 1, **result("known", "locutor-teste")}))
        finally:
            release.set()

    def test_latest_turn_replaces_pending_turn_and_old_result_is_discarded(self):
        events, seen = [], []
        release = threading.Event()
        entered = threading.Event()
        def identify(pcm, cancelled):
            seen.append(pcm)
            if pcm == b"old":
                entered.set()
                release.wait(2)
            return result("known", pcm.decode())
        worker = SpeakerWorker(Mock(identify=identify), lambda kind, **fields: events.append(fields))
        self.addCleanup(worker.close)
        try:
            worker.start(1, b"old")
            self.assertTrue(entered.wait(1))
            worker.start(2, b"skipped")
            worker.start(3, b"latest")
            self.assertEqual(worker.jobs.qsize(), 1)
            release.set()
            self.assertTrue(wait_until(lambda: len(seen) == 2 and not worker.results.empty()))
            worker.poll()
            self.assertEqual(seen, [b"old", b"latest"])
            self.assertEqual([e["id"] for e in events if e["phase"] == "known"], [3])
            self.assertEqual(events[-1]["speaker_id"], "latest")
        finally:
            release.set()

    def test_cancel_drops_already_finished_result(self):
        events = []
        worker = SpeakerWorker(Mock(identify=lambda *args: result("known", "locutor-teste")),
                               lambda kind, **fields: events.append(fields))
        self.addCleanup(worker.close)
        worker.start(1, PCM)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.cancel()
        worker.poll()
        self.assertEqual([e["phase"] for e in events], ["identifying"])

    def test_unexpected_failure_is_sanitized_and_worker_keeps_running(self):
        events = []
        api = Mock()
        api.identify.side_effect = [RuntimeError("private-key"), result("unknown", "speaker_0")]
        worker = SpeakerWorker(api, lambda kind, **fields: events.append(fields))
        self.addCleanup(worker.close)
        for value in (1, 2):
            worker.start(value, PCM)
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
        self.assertEqual(events[1]["phase"], "error")
        self.assertNotIn("private-key", str(events))
        self.assertEqual(events[-1]["phase"], "unknown")

    def test_close_has_bounded_wait_even_when_http_has_not_returned(self):
        release, entered = threading.Event(), threading.Event()
        def identify(*args):
            entered.set()
            release.wait(2)
            return result("known", "locutor-teste")
        events = []
        worker = SpeakerWorker(Mock(identify=identify), lambda kind, **fields: events.append(fields))
        try:
            worker.start(1, PCM)
            self.assertTrue(entered.wait(1))
            start = time.monotonic()
            worker.close()
            self.assertLess(time.monotonic() - start, .3)
            worker.start(2, PCM)
            release.set()
            worker.thread.join(timeout=1)
            worker.poll()
            self.assertEqual([e["phase"] for e in events], ["identifying"])
        finally:
            release.set()
            worker.close()


if __name__ == "__main__":
    unittest.main()
