"""Behavior tests for speakers."""

import threading
import time
import unittest
from unittest.mock import Mock
from xupon.features.people.identification import SpeakerWorker
from xupon.adapters.speaker_identification.elevenlabs.identifier import result
from tests.support.speakers import PCM, wait_until


class WorkerTests(unittest.TestCase):
    def test_emits_only_through_poll_and_start_never_blocks_on_network(self) -> None:
        """Given a turn-scoped speaker identification worker,
        When recognition starts with a slow network,
        Then startup returns immediately and events are emitted only through polling.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L177-L199
        """
        events = []
        release = threading.Event()
        entered = threading.Event()

        def identify(pcm, cancelled):
            entered.set()
            release.wait(2)
            return result("known", "locutor-teste")

        worker = SpeakerWorker(
            Mock(identify=identify),
            lambda kind, **fields: events.append((kind, fields)),
        )
        self.addCleanup(worker.close)
        try:
            start = time.monotonic()
            worker.start(1, PCM)
            self.assertLess(time.monotonic() - start, 0.1)
            self.assertTrue(entered.wait(1))
            self.assertEqual(events[0][1]["phase"], "identifying")
            release.set()
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            self.assertEqual(len(events), 1)
            worker.poll()
            self.assertEqual(
                events[-1], ("speaker", {"id": 1, **result("known", "locutor-teste")})
            )
        finally:
            release.set()

    def test_latest_turn_replaces_pending_turn_and_old_result_is_discarded(
        self,
    ) -> None:
        """Given a turn-scoped speaker identification worker,
        When a new turn replaces a pending one,
        Then late results from the old turn are discarded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L201-L226
        """
        events, seen = [], []
        release = threading.Event()
        entered = threading.Event()

        def identify(pcm, cancelled):
            seen.append(pcm)
            if pcm == b"old":
                entered.set()
                release.wait(2)
            return result("known", pcm.decode())

        worker = SpeakerWorker(
            Mock(identify=identify), lambda kind, **fields: events.append(fields)
        )
        self.addCleanup(worker.close)
        try:
            worker.start(1, b"old")
            self.assertTrue(entered.wait(1))
            worker.start(2, b"skipped")
            worker.start(3, b"latest")
            self.assertEqual(worker.jobs.qsize(), 1)
            release.set()
            self.assertTrue(
                wait_until(lambda: len(seen) == 2 and not worker.results.empty())
            )
            worker.poll()
            self.assertEqual(seen, [b"old", b"latest"])
            self.assertEqual([e["id"] for e in events if e["phase"] == "known"], [3])
            self.assertEqual(events[-1]["speaker_id"], "latest")
        finally:
            release.set()

    def test_cancel_drops_already_finished_result(self) -> None:
        """Given a turn-scoped speaker identification worker,
        When cancellation arrives after recognition but before polling,
        Then the finished result is dropped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L228-L237
        """
        events = []
        worker = SpeakerWorker(
            Mock(identify=lambda *args: result("known", "locutor-teste")),
            lambda kind, **fields: events.append(fields),
        )
        self.addCleanup(worker.close)
        worker.start(1, PCM)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.cancel()
        worker.poll()
        self.assertEqual([e["phase"] for e in events], ["identifying"])

    def test_unexpected_failure_is_sanitized_and_worker_keeps_running(self) -> None:
        """Given a turn-scoped speaker identification worker,
        When the provider raises an unexpected exception,
        Then the diagnostic is sanitized and the worker remains usable.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L239-L251
        """
        events = []
        api = Mock()
        api.identify.side_effect = [
            RuntimeError("private-key"),
            result("unknown", "speaker_0"),
        ]
        worker = SpeakerWorker(api, lambda kind, **fields: events.append(fields))
        self.addCleanup(worker.close)
        for value in (1, 2):
            worker.start(value, PCM)
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
        self.assertEqual(events[1]["phase"], "error")
        self.assertNotIn("private-key", str(events))
        self.assertEqual(events[-1]["phase"], "unknown")

    def test_close_has_bounded_wait_even_when_http_has_not_returned(self) -> None:
        """Given a turn-scoped speaker identification worker,
        When shutdown starts while HTTP is still waiting,
        Then the caller's wait stays bounded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_speakers.py#L253-L274
        """
        release, entered = threading.Event(), threading.Event()

        def identify(*args):
            entered.set()
            release.wait(2)
            return result("known", "locutor-teste")

        events = []
        worker = SpeakerWorker(
            Mock(identify=identify), lambda kind, **fields: events.append(fields)
        )
        try:
            worker.start(1, PCM)
            self.assertTrue(entered.wait(1))
            start = time.monotonic()
            worker.close()
            self.assertLess(time.monotonic() - start, 0.3)
            worker.start(2, PCM)
            release.set()
            worker.thread.join(timeout=1)
            worker.poll()
            self.assertEqual([e["phase"] for e in events], ["identifying"])
        finally:
            release.set()
            worker.close()
