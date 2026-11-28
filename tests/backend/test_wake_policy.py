"""Protocol compatibility and backend-owned activation without a terminal or hardware."""

from contextlib import ExitStack
from io import StringIO
import json
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np

from xupon.bootstrap import worker
from xupon.bootstrap.protocol import decode_command, read_commands
from xupon.voice_interaction.wake_word.policy import WakePolicy


class WireContractTests(TestCase):
    def test_terminal_commands(self):
        fixture = Path(__file__).resolve().parents[2] / "contracts/terminal-worker.json"
        data = json.loads(fixture.read_text())
        for message in data["valid_commands"]:
            self.assertEqual(decode_command(json.dumps(message)), message)
        for bad in data["invalid_commands"]:
            with self.subTest(message=bad), self.assertRaises(ValueError):
                decode_command(json.dumps(bad))

    def test_reader_routes_panel_requests_and_ends_on_eof(self):
        route = [{"command": "calendar_view", "request": 6, "date": "2026-04-01"},
                 {"command": "adjust_threshold", "increase": True}]
        commands, panel = Queue(), []
        read_commands(StringIO("\n".join(map(json.dumps, route))), commands, panel.append, panel.append)
        self.assertEqual(panel, route[:1])
        self.assertEqual(commands.get_nowait(), route[1])
        self.assertEqual(commands.get_nowait(), {"command": "shutdown"})


class WakePolicyTests(TestCase):
    def test_shared_frame_sequences_match_the_original_detector(self):
        path = Path(__file__).resolve().parents[2] / "contracts/wake-policy.json"
        for case in json.loads(path.read_text()):
            now = 0.0
            policy = WakePolicy(case["threshold"], case["confirm_frames"], case["cooldown_ms"],
                                lambda *_a, **_k: None, lambda: now)
            for ms, score, accepted in case["frames"]:
                now = ms / 1000
                self.assertEqual(policy.update(score), accepted)

    def test_incomplete_and_blocked_edges_do_not_fire_later(self):
        now = 0.0
        policy = WakePolicy(0.75, 2, 2000, lambda *_a, **_k: None, lambda: now)
        for score in [float("nan"), 1., None, 1., -1., 1., 1.2, 0., .75]:
            self.assertFalse(policy.update(score))
        self.assertTrue(policy.update(.75))
        now = 1.0
        self.assertFalse(policy.update(0.))
        self.assertFalse(policy.update(1.))
        now = 2.0
        self.assertFalse(policy.update(1.))
        self.assertFalse(policy.update(0.))
        self.assertFalse(policy.update(.75))
        self.assertTrue(policy.update(.75))

    def test_adjustments_reset_confirmation_and_keep_the_repeat_lock(self):
        policy = WakePolicy(.999622, 2, 0, lambda *_a, **_k: None)
        self.assertFalse(policy.update(1.))
        policy.adjust(False)
        self.assertEqual(policy.threshold, .989622)
        self.assertEqual(policy.progress, 0)
        self.assertFalse(policy.update(1.))
        self.assertTrue(policy.update(1.))
        policy.adjust(True)
        self.assertEqual(policy.threshold, .999622)
        self.assertFalse(policy.update(1.))
        for _ in range(120):
            policy.adjust(False)
        self.assertEqual(policy.threshold, .01)
        for _ in range(120):
            policy.adjust(True)
        self.assertEqual(policy.threshold, 1.)


class HeadlessWakeTests(TestCase):
    def test_detector_only_publishes_each_wake_once_in_both_modes(self):
        for pipeline in ("streaming", "legacy"):
            with self.subTest(pipeline=pipeline), ExitStack() as patches:
                events = []
                args = SimpleNamespace(model=Path("test.onnx"), pipeline=pipeline, playback_backend="auto",
                                       device=None, denoise=False, raw_audio=False, no_transcription=True,
                                       no_answer=True, no_voice=True, cloud_project=None,
                                       threshold=.8, confirm_frames=2, cooldown_ms=0)
                patches.enter_context(patch.object(worker, "emit", side_effect=lambda event, **k: events.append((event, k))))
                patches.enter_context(patch.object(worker, "load_model", return_value=(object(), None)))
                patches.enter_context(patch.object(worker, "predict_frame",
                    side_effect=[(-12., score) for score in (.8, .9, .95, .2, .8, .95)]))
                pending = Queue()
                patches.enter_context(patch.object(worker.queue, "Queue", return_value=pending))
                patches.enter_context(patch.object(worker, "start_input", return_value=None))
                for module, symbol in (("calendar.service", "CalendarBrowser"), ("reminders.settings", "NtfySettingsWorker")):
                    patches.enter_context(patch(f"xupon.features.{module}.{symbol}"))
                device = MagicMock()
                device.generation, device.waiting, device.supports_barge_in = 0, False, False
                device.sample_rate, device.name, device.output_name = 16_000, "fixture", "fixture"
                device.__enter__.return_value = device
                calls = 0

                def read():
                    nonlocal calls
                    calls += 1
                    if calls == 6:
                        pending.put({"command": "shutdown"})
                    return np.zeros(1280, dtype=np.float32)

                device.read.side_effect = read
                patches.enter_context(patch("xupon.adapters.audio.windows_host.client.AudioHost", return_value=device))
                patches.enter_context(patch("xupon.adapters.audio.portaudio.microphone.Microphone", return_value=device))
                worker.listen(args)
                self.assertEqual([data["id"] for tag, data in events if tag == "turn_started"], [1, 2])
                self.assertEqual([data["sequence"] for tag, data in events if tag == "frame"], list(range(1, 7)))
