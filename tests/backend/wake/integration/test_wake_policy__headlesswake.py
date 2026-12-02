"""Protocol compatibility and backend-owned activation without a terminal or hardware."""

from contextlib import ExitStack
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
import numpy as np
from xupon.bootstrap import streaming_worker, worker


class HeadlessWakeTests(TestCase):
    def test_detector_only_publishes_each_wake_once_in_both_modes(self) -> None:
        """Given a worker in streaming or legacy mode,
        When frames cross the wake threshold and stay high,
        Then each distinct confirmed wake publishes just one turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_wake_policy.py#L85-L120
        """
        for pipeline in ("streaming", "legacy"):
            with self.subTest(pipeline=pipeline), ExitStack() as patches:
                owner = worker if pipeline == "legacy" else streaming_worker
                events = []
                args = SimpleNamespace(
                    model=Path("test.onnx"),
                    pipeline=pipeline,
                    playback_backend="auto",
                    device=None,
                    denoise=False,
                    raw_audio=False,
                    no_transcription=True,
                    no_answer=True,
                    no_voice=True,
                    text_only=False,
                    cloud_project=None,
                    threshold=0.8,
                    confirm_frames=2,
                    cooldown_ms=0,
                )
                patches.enter_context(
                    patch.object(
                        owner,
                        "emit",
                        side_effect=lambda event, **k: events.append((event, k)),
                    )
                )
                patches.enter_context(
                    patch.object(owner, "load_model", return_value=(object(), None))
                )
                patches.enter_context(
                    patch.object(
                        owner,
                        "predict_frame",
                        side_effect=[
                            (-12.0, score) for score in (0.8, 0.9, 0.95, 0.2, 0.8, 0.95)
                        ],
                    )
                )
                pending = Queue()
                patches.enter_context(
                    patch.object(owner.queue, "Queue", return_value=pending)
                )
                patches.enter_context(
                    patch.object(owner, "start_input", return_value=None)
                )
                for module, symbol in (
                    ("calendar.service", "CalendarBrowser"),
                    ("reminders.settings", "NtfySettingsWorker"),
                ):
                    patches.enter_context(patch(f"xupon.features.{module}.{symbol}"))
                device = MagicMock()
                device.generation, device.waiting, device.supports_barge_in = (
                    0,
                    False,
                    False,
                )
                device.sample_rate, device.name, device.output_name = (
                    16_000,
                    "fixture",
                    "fixture",
                )
                device.__enter__.return_value = device
                calls = 0

                def read():
                    nonlocal calls
                    calls += 1
                    if calls == 6:
                        pending.put({"command": "shutdown"})
                    return np.zeros(1280, dtype=np.float32)

                device.read.side_effect = read
                patches.enter_context(
                    patch(
                        "xupon.adapters.audio.windows_host.client.AudioHost",
                        return_value=device,
                    )
                )
                patches.enter_context(
                    patch(
                        "xupon.adapters.audio.portaudio.microphone.Microphone",
                        return_value=device,
                    )
                )
                worker.listen(args)
                self.assertEqual(
                    [data["id"] for tag, data in events if tag == "turn_started"],
                    [1, 2],
                )
                self.assertEqual(
                    [data["sequence"] for tag, data in events if tag == "frame"],
                    list(range(1, 7)),
                )
