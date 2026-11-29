"""Verify what Parakeet receives and how terminal recognition events are delivered."""

import queue
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.support.recognition import SILENCE, VOICE, TaggedVad
from tests.support.turns import wait_until
from xupon.adapters.stt.uncloseai.model import SpeechError, prepare_model
from xupon.adapters.stt.uncloseai.recognizer import UncloseSpeech
from xupon.bootstrap.regional import message
from xupon.voice_interaction.speech_input.observed import transcriber
from xupon.voice_interaction.speech_input.ports import RecognitionEvent


class UncloseSpeechTests(unittest.TestCase):
    def test_unclose_finalizes_at_the_local_endpoint_in_both_modes(self) -> None:
        """Given a final-only recognizer wrapped by production voice diagnostics,
        When a voiced command reaches the local endpoint in either pipeline,
        Then capture finishes and the final text arrives without waiting for a partial.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        for streaming, frames, reason in (
            (False, 32, "silence"),
            (True, 16, "semantic"),
        ):
            with self.subTest(streaming=streaming):
                api = UncloseSpeech(lambda _: "Marque uma reunião.")
                self.addCleanup(api.close)
                published = []
                with (
                    patch(
                        "xupon.voice_interaction.speech_input.observed.active",
                        return_value=object(),
                    ),
                    patch(
                        "xupon.voice_interaction.speech_input.observed.record_provider"
                    ),
                    patch(
                        "xupon.voice_interaction.speech_input.transcription.SileroVad",
                        return_value=TaggedVad(),
                    ),
                    patch(
                        "xupon.voice_interaction.capture.smart_turn.SmartTurn",
                        return_value=Mock(probability=lambda _: 0.95),
                    ),
                ):
                    command = transcriber(
                        api,
                        lambda _, **fields: published.append(fields),
                        smart_turn=streaming,
                        listening_feedback=streaming,
                    )
                    self.addCleanup(command.shutdown)
                    self.assertTrue(command.start(1, 0))
                    command.feed(1, VOICE * 6)
                    command.feed(2, SILENCE * frames)

                    def complete() -> bool:
                        command.poll()
                        return not command.busy

                    self.assertTrue(wait_until(complete))
                final = published[-1]
                self.assertEqual(final["phase"], "done")
                self.assertEqual(final["text"], "Marque uma reunião.")
                self.assertEqual(final["endpoint_reason"], reason)

    def test_unclose_prepares_missing_assets_and_reuses_complete_cache(self) -> None:
        """Given a partial model cache,
        When the worker prepares Parakeet twice,
        Then it downloads the pinned public assets once and starts offline with complete weights.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            asset = target / "weights"
            asset.write_bytes(b"x")

            def download(*args: object, **options: object) -> None:
                asset.write_bytes(b"xx")

            with (
                patch("xupon.adapters.stt.uncloseai.model.FILES", {"weights": 2}),
                patch(
                    "xupon.adapters.stt.uncloseai.model.snapshot_download",
                    side_effect=download,
                ) as fetch,
            ):
                prepare_model(target)
                prepare_model(target)
                fetch.assert_called_once()
                self.assertIs(fetch.call_args.kwargs["token"], False)
                self.assertEqual(fetch.call_args.kwargs["local_dir"], target)
                self.assertEqual(fetch.call_args.kwargs["allow_patterns"], ["weights"])

    def test_unclose_runs_inference_once_after_finish_with_ordered_pcm(self) -> None:
        """Given separate PCM blocks,
        When the capture commits twice,
        Then the local model sees the combined PCM once and delivers one final text result.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        inference = Mock(return_value=" Olá, mundo! ")
        api = UncloseSpeech(inference)
        self.addCleanup(api.close)
        events: queue.Queue[RecognitionEvent] = queue.Queue()
        stream = api.open_stream(events.put)
        stream.send(b"\x01\x02")
        stream.send(b"\x03\x04")
        inference.assert_not_called()
        stream.finish()
        stream.finish()
        self.assertEqual(events.get(timeout=2), {"kind": "done", "text": "Olá, mundo!"})
        inference.assert_called_once_with(bytearray(b"\x01\x02\x03\x04"))
        self.assertTrue(events.empty())

    def test_unclose_local_inference_failure_is_reported(self) -> None:
        """Given a local model that raises an inference error,
        When the recognizer commits a command,
        Then it delivers a localized error without exposing model internals.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        api = UncloseSpeech(Mock(side_effect=RuntimeError("model internals")))
        self.addCleanup(api.close)
        events: queue.Queue[RecognitionEvent] = queue.Queue()
        stream = api.open_stream(events.put)
        stream.send(b"\x00\x01")
        stream.finish()
        self.assertEqual(
            events.get(timeout=2),
            {"kind": "error", "message": message("stt.uncloseai_unavailable")},
        )

    def test_unclose_cancellation_drops_queued_work_and_running_result(self) -> None:
        """Given an active inference and a queued command,
        When both turns are cancelled,
        Then the next command transcribes without publishing either obsolete result.

        Source: docs/engineering/providers.md#uncloseai-parakeet-v3
        """
        started, release = threading.Event(), threading.Event()
        calls = []

        def inference(pcm: bytearray) -> str:
            calls.append(bytes(pcm))
            if pcm == b"\x01\x00":
                started.set()
                release.wait(2)
                return "Old result"
            return "New result"

        api = UncloseSpeech(inference)
        self.addCleanup(api.close)
        self.addCleanup(release.set)
        events: queue.Queue[RecognitionEvent] = queue.Queue()
        active = api.open_stream(events.put)
        active.send(b"\x01\x00")
        active.finish()
        self.assertTrue(started.wait(2))
        queued = api.open_stream(events.put)
        queued.send(b"\x02\x00")
        queued.finish()
        queued.cancel()
        active.cancel()
        next_stream = api.open_stream(events.put)
        next_stream.send(b"\x03\x00")
        next_stream.finish()
        release.set()
        self.assertEqual(events.get(timeout=2), {"kind": "done", "text": "New result"})
        self.assertEqual(calls, [b"\x01\x00", b"\x03\x00"])
        self.assertTrue(events.empty())
        api.close()
        with self.assertRaises(SpeechError):
            api.open_stream(events.put)
