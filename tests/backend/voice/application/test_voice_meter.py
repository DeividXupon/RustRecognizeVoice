"""Meter position and cancellation follow playback acknowledgements."""

import io
import json
import threading
import unittest
from unittest.mock import Mock, patch
from tests.support.playback import FakePlayer, wait_until, wav
from xupon.voice_interaction.speech_output.playback import (
    AudioEnvelope,
    WindowsPlayback,
)
from xupon.voice_interaction.speech_output.legacy import VoiceWorker


class VoiceMeterTests(unittest.TestCase):
    def test_envelope_uses_audio_at_played_cursor_and_silence_has_no_motion(
        self,
    ) -> None:
        """Given a playback meter reading synthetic device progress,
        When audio at the physical cursor changes to silence,
        Then the envelope follows played samples and silence produces no motion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L15-L24
        """
        import numpy as np

        envelope = AudioEnvelope(
            np.concatenate((np.zeros(960), np.full(960, 0.5), np.full(960, 0.25))),
            24000,
        )
        self.assertEqual(envelope.at(0), -90)
        self.assertEqual(envelope.at(0.04), -90)
        self.assertAlmostEqual(envelope.at(0.08), -6.0206, places=4)
        self.assertAlmostEqual(envelope.at(0.12), -12.0412, places=4)
        self.assertEqual(envelope.at(0.13), -90)
        self.assertEqual(envelope.at(-1), -90)

    def test_windows_meter_follows_device_progress_and_rejects_bad_positions(
        self,
    ) -> None:
        """Given a playback meter reading synthetic device progress,
        When the native host reports progress and malformed positions,
        Then the meter follows valid positions and rejects invalid ones.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L26-L46
        """
        import numpy as np

        player = WindowsPlayback.__new__(WindowsPlayback)
        player.position_seconds = 0
        player.envelope = AudioEnvelope(
            np.concatenate((np.zeros(960), np.full(960, 0.5))), 24000
        )
        player.ready, player.done, player.cancelled = (
            threading.Event() for _ in range(3)
        )
        player.error = None
        player.stderr = io.BytesIO()
        events = [
            dict(event="started", message="Test Speaker"),
            dict(event="progress", position_seconds=0.08),
            dict(event="progress", position_seconds=-1),
            dict(event="progress", position_seconds="invalid"),
            dict(event="finished"),
        ]
        player.process = Mock(stdout=[json.dumps(event).encode() for event in events])
        player.process.wait.return_value = 0
        player._read_events()
        self.assertEqual(player.position_seconds, 0.08)
        self.assertAlmostEqual(player.voice_level, -6.0206, places=4)
        with patch(
            "xupon.voice_interaction.speech_output.playback.time.monotonic",
            return_value=player.position_updated_at + 0.21,
        ):
            self.assertEqual(player.voice_level, -90)
        self.assertTrue(player.done.is_set())
        self.assertIsNone(player.error)

    def worker(self):
        events = []
        player = FakePlayer()
        player.voice_level = -12.0
        worker = VoiceWorker(
            Mock(synthesize=Mock(return_value=wav())),
            lambda event, **fields: events.append(dict(event=event, **fields)),
            player_factory=Mock(return_value=player),
        )
        self.addCleanup(worker.close)
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.poll()
        self.assertEqual(
            events[-1], dict(event="voice_level", id=1, level_db=-12.0, playing=True)
        )
        return worker, player, events

    def test_legacy_eyes_follow_the_player_position_and_clear_on_cancel(self) -> None:
        """Given a playback meter reading synthetic device progress,
        When legacy playback advances and is cancelled,
        Then the eyes and reply timing follow the played position and clear on cancellation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L62-L78
        """
        player, events = FakePlayer(), []
        player.voice_level = -12.0
        player.position_seconds = 0.0
        worker = VoiceWorker(
            Mock(synthesize=Mock(return_value=wav())),
            lambda event, **fields: events.append(dict(event=event, **fields)),
            player_factory=Mock(return_value=player),
        )
        self.addCleanup(worker.close)
        worker.start(2, "[sad] Uma frase. [happy] Outra frase.")
        for seconds, expected in [(0.0, "sad"), (2.0, "happy")]:
            player.position_seconds = seconds
            self.assertTrue(
                wait_until(
                    lambda: (
                        worker.latest_level is not None
                        and worker.latest_level.get("expression") == expected
                    )
                )
            )
            worker.poll()
            self.assertEqual(events[-1]["expression"], expected)
            self.assertEqual(
                events[-1]["reply_timing"],
                {"played_ms": round(seconds * 1000), "duration_ms": None},
            )
        worker.cancel(notify=True)
        self.assertNotIn("expression", events[-1])
        self.assertNotIn("reply_timing", events[-1])

    def test_legacy_meter_keeps_only_latest_value_and_resets_when_device_drains(
        self,
    ) -> None:
        """Given a playback meter reading synthetic device progress,
        When legacy meter samples queue before drain,
        Then only the latest value survives and drain clears the meter.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L80-L93
        """
        worker, player, events = self.worker()
        player.voice_level = -90.0
        self.assertTrue(
            wait_until(
                lambda: (
                    worker.latest_level is not None
                    and worker.latest_level["level_db"] == -90
                )
            )
        )
        self.assertTrue(worker.results.empty())
        worker.poll()
        self.assertEqual(
            events[-1], dict(event="voice_level", id=1, level_db=-90.0, playing=True)
        )
        player.active = False
        self.assertTrue(
            wait_until(
                lambda: not worker.output_active.is_set() and not worker.results.empty()
            )
        )
        worker.poll()
        self.assertEqual(
            events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False)
        )
        self.assertEqual(events[-1]["phase"], "done")

    def test_legacy_meter_cancel_clears_pending_samples_and_cannot_restart(
        self,
    ) -> None:
        """Given a playback meter reading synthetic device progress,
        When legacy output is cancelled with samples pending,
        Then pending values cannot restart the meter.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L95-L103
        """
        worker, player, events = self.worker()
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(1))
        worker.poll()
        self.assertEqual(
            events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False)
        )
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertIsNone(worker.latest_level)

    def test_legacy_meter_error_returns_to_microphone(self) -> None:
        """Given a playback meter reading synthetic device progress,
        When legacy playback reports an error,
        Then the meter returns to microphone input.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_voice_meter.py#L105-L113
        """
        worker, player, events = self.worker()
        player.error = "Saída desconectada"
        player.active = False
        self.assertTrue(
            wait_until(
                lambda: not worker.output_active.is_set() and not worker.results.empty()
            )
        )
        worker.poll()
        self.assertEqual(
            events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False)
        )
        self.assertEqual(events[-1]["phase"], "error")
