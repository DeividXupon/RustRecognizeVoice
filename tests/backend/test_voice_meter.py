"""Meter position and cancellation follow playback acknowledgements."""

import io
import json
import threading
import unittest
from unittest.mock import Mock, patch

from test_tts import FakePlayer, wait_until, wav
from xupon.voice_interaction.speech_output.playback import AudioEnvelope, WindowsPlayback
from xupon.voice_interaction.speech_output.legacy import VoiceWorker


class VoiceMeterTests(unittest.TestCase):
    def test_envelope_uses_audio_at_played_cursor_and_silence_has_no_motion(self):
        import numpy as np
        envelope = AudioEnvelope(np.concatenate((np.zeros(960), np.full(960, .5),
                                                  np.full(960, .25))), 24000)
        self.assertEqual(envelope.at(0), -90)
        self.assertEqual(envelope.at(.04), -90)
        self.assertAlmostEqual(envelope.at(.08), -6.0206, places=4)
        self.assertAlmostEqual(envelope.at(.12), -12.0412, places=4)
        self.assertEqual(envelope.at(.13), -90)
        self.assertEqual(envelope.at(-1), -90)

    def test_windows_meter_follows_device_progress_and_rejects_bad_positions(self):
        import numpy as np
        player = WindowsPlayback.__new__(WindowsPlayback)
        player.position_seconds = 0
        player.envelope = AudioEnvelope(np.concatenate((np.zeros(960), np.full(960, .5))), 24000)
        player.ready, player.done, player.cancelled = (threading.Event() for _ in range(3))
        player.error = None
        player.stderr = io.BytesIO()
        events = [dict(event="started", message="Test Speaker"),
                  dict(event="progress", position_seconds=.08),
                  dict(event="progress", position_seconds=-1),
                  dict(event="progress", position_seconds="invalid"), dict(event="finished")]
        player.process = Mock(stdout=[json.dumps(event).encode() for event in events])
        player.process.wait.return_value = 0
        player._read_events()
        self.assertEqual(player.position_seconds, .08)
        self.assertAlmostEqual(player.voice_level, -6.0206, places=4)
        with patch("xupon.voice_interaction.speech_output.playback.time.monotonic", return_value=player.position_updated_at + .21):
            self.assertEqual(player.voice_level, -90)
        self.assertTrue(player.done.is_set())
        self.assertIsNone(player.error)

    def worker(self):
        events = []
        player = FakePlayer()
        player.voice_level = -12.0
        worker = VoiceWorker(Mock(synthesize=Mock(return_value=wav())),
                             lambda event, **fields: events.append(dict(event=event, **fields)),
                             player_factory=Mock(return_value=player))
        self.addCleanup(worker.close)
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.poll()
        self.assertEqual(events[-1], dict(event="voice_level", id=1, level_db=-12.0, playing=True))
        return worker, player, events

    def test_legacy_eyes_follow_the_player_position_and_clear_on_cancel(self):
        player, events = FakePlayer(), []
        player.voice_level = -12.
        player.position_seconds = 0.
        worker = VoiceWorker(Mock(synthesize=Mock(return_value=wav())),
                             lambda event, **fields: events.append(dict(event=event, **fields)),
                             player_factory=Mock(return_value=player))
        self.addCleanup(worker.close)
        worker.start(2, "[sad] Uma frase. [happy] Outra frase.")
        for seconds, expected in [(0., "sad"), (2., "happy")]:
            player.position_seconds = seconds
            self.assertTrue(wait_until(lambda: worker.latest_level is not None
                                      and worker.latest_level.get("expression") == expected))
            worker.poll()
            self.assertEqual(events[-1]["expression"], expected)
        worker.cancel(notify=True)
        self.assertNotIn("expression", events[-1])

    def test_legacy_meter_keeps_only_latest_value_and_resets_when_device_drains(self):
        worker, player, events = self.worker()
        player.voice_level = -90.0
        self.assertTrue(wait_until(lambda: worker.latest_level is not None
                                  and worker.latest_level["level_db"] == -90))
        self.assertTrue(worker.results.empty())
        worker.poll()
        self.assertEqual(events[-1], dict(event="voice_level", id=1, level_db=-90.0, playing=True))
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()
                                  and not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "done")

    def test_legacy_meter_cancel_clears_pending_samples_and_cannot_restart(self):
        worker, player, events = self.worker()
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(1))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertIsNone(worker.latest_level)

    def test_legacy_meter_error_returns_to_microphone(self):
        worker, player, events = self.worker()
        player.error = "Saída desconectada"
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()
                                  and not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "error")
