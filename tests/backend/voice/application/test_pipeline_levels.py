"""Behavior tests for pipeline levels."""

import asyncio
import unittest
from xupon.adapters.audio.windows_host.client import AudioHostError
from xupon.voice_interaction.turns.state import Metrics, Turn
from xupon.voice_interaction.speech_output.output import (
    AsyncOutput,
    PlaybackLevels,
    pcm_chunks,
)
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from tests.support.turns import FakeHost


class ClockedHost(FakeHost):
    """Advance the playback clock independently of incoming PCM."""

    def __init__(self):
        super().__init__(auto_drain=False)

    def write_output(self, turn_id, pcm):
        with self.lock:
            self.writes.append((turn_id, pcm))


class OutputLevelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.host = ClockedHost()
        self.events = []
        self.output = AsyncOutput(
            self.host,
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
        )
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.output.close()

    async def until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.005)

    async def play(self, pcm, meter=True, turn_id=1):
        turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
        task = asyncio.create_task(
            self.output.play(turn, pcm_chunks(pcm), lambda: None, meter=meter)
        )
        self.tasks.append(task)
        await self.until(lambda: len(self.host.finishes) == len(self.tasks))
        return task, self.host.finishes[-1]

    async def report(self, output_id, kind, frames=0, **fields):
        before = len(self.events)
        self.host.events.put(
            dict(event=kind, turn_id=output_id, played_frames=frames, **fields)
        )
        await self.until(lambda: self.host.events.empty())
        return self.events[before:]

    async def test_levels_follow_played_frames_not_download_and_reset_after_drain(
        self,
    ) -> None:
        # Three chunks arrive together and play at distinct clock positions.
        """Given a device reporting its physical playback cursor,
        When download gets ahead of playback then the device drains,
        Then the meter follows played frames and clears at drain.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L53-L71
        """
        task, output_id = await self.play(
            b"\x00\x40" * 2400 + bytes(4800) + b"\x00\x20" * 2400
        )
        self.assertEqual(self.events, [])
        (first,) = await self.report(output_id, "started", 480)
        self.assertEqual(first["id"], 1)
        self.assertTrue(first["playing"])
        self.assertNotIn("reply_timing", first)
        self.assertAlmostEqual(first["level_db"], -6.02, places=2)
        (silent,) = await self.report(output_id, "progress", 2880)
        self.assertEqual(silent["level_db"], -90)
        (quiet,) = await self.report(output_id, "progress", 5280)
        self.assertAlmostEqual(quiet["level_db"], -12.04, places=2)
        (stalled,) = await self.report(output_id, "progress", 5280)
        self.assertEqual(stalled["level_db"], -90)
        await self.report(output_id, "drained", 7200)
        self.assertTrue(await task)
        self.assertEqual(
            self.events[-1],
            dict(event="voice_level", id=1, playing=False, level_db=-90),
        )
        self.assertEqual(sum(not event["playing"] for event in self.events), 1)
        self.assertEqual(await self.report(output_id, "progress", 7200), [])

    async def test_reply_clock_uses_the_device_and_adds_duration_when_ready(
        self,
    ) -> None:
        """Given streaming reply PCM submitted to a clocked device,
        When the device starts and more audio becomes available,
        Then captions get audible progress and the measured duration once known.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """
        turn = Turn(1, "", [], Metrics(1, "/dev/null"))
        track = ExpressionTrack()
        task = asyncio.create_task(
            self.output.play(
                turn,
                pcm_chunks(bytes(48000)),
                lambda: None,
                expressions=track,
                reply=True,
            )
        )
        self.tasks.append(task)
        await self.until(lambda: bool(self.host.finishes))
        output = self.host.finishes[0]
        (started,) = await self.report(output, "started", 2400)
        self.assertEqual(
            started["reply_timing"], {"played_ms": 100, "duration_ms": None}
        )
        track.duration = 1.0
        (progress,) = await self.report(output, "progress", 12000)
        self.assertEqual(
            progress["reply_timing"], {"played_ms": 500, "duration_ms": 1000}
        )
        await self.report(output, "drained", 24000)
        self.assertTrue(await task)
        self.assertFalse(self.events[-1]["playing"])
        self.assertNotIn("reply_timing", self.events[-1])

    async def test_cancel_clears_meter_and_old_progress_cannot_change_new_output(
        self,
    ) -> None:
        """Given a device reporting its physical playback cursor,
        When a cancelled output sends late progress,
        Then the old meter clears and cannot affect a new output.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L73-L86
        """
        task, old_id = await self.play(b"\x00\x40" * 2400)
        await self.report(old_id, "started", 480)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.events[-1]["playing"])
        new_task, new_id = await self.play(b"\x00\x20" * 2400, turn_id=2)
        self.assertEqual(await self.report(old_id, "progress", 960), [])
        (fresh,) = await self.report(new_id, "started", 480)
        self.assertEqual(fresh["id"], 2)
        self.assertAlmostEqual(fresh["level_db"], -12.04, places=2)
        await self.report(new_id, "drained", 2400)
        self.assertTrue(await new_task)

    async def test_device_error_clears_meter(self) -> None:
        """Given a device reporting its physical playback cursor,
        When the active device reports an error,
        Then the visible meter clears.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L88-L95
        """
        task, output_id = await self.play(b"\x00\x40" * 2400)
        await self.report(output_id, "started", 480)
        await self.report(output_id, "error", 480, message="Saída indisponível")
        with self.assertRaises(AudioHostError):
            await task
        self.assertFalse(self.events[-1]["playing"])
        self.assertIsNone(self.output.active_turn)

    async def test_chime_does_not_emit_voice_levels(self) -> None:
        """Given a device reporting its physical playback cursor,
        When a notification chime plays,
        Then it cannot publish reply voice levels.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L97-L103
        """
        task, output_id = await self.play(b"\x00\x40" * 2400, meter=False)
        await self.report(output_id, "started", 480)
        await self.report(output_id, "progress", 960)
        await self.report(output_id, "drained", 2400)
        self.assertTrue(await task)
        self.assertEqual(self.events, [])


class PlaybackEnvelopeTests(unittest.TestCase):
    def test_partial_network_packets_and_short_final_window_keep_correct_energy(
        self,
    ) -> None:
        """Given a stream of PCM energy measurements,
        When packets split windows or end with a short tail,
        Then the corresponding played window has the correct energy.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L107-L114
        """
        levels = PlaybackLevels()
        pcm = b"\x00\x40" * 500
        for offset in range(0, len(pcm), 34):
            levels.feed(pcm[offset : offset + 34])
        self.assertAlmostEqual(levels.level(480), -6.02, places=2)
        self.assertAlmostEqual(levels.level(500), -6.02, places=2)
        self.assertEqual(levels.level(501), -90)

    def test_level_storage_stays_bounded_during_long_speech(self) -> None:
        """Given a stream of PCM energy measurements,
        When speech continues for many windows,
        Then meter storage stays bounded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_pipeline_levels.py#L116-L122
        """
        levels = PlaybackLevels()
        for chunk in range(2000):
            levels.feed(b"\x00\x40" * 2400)
            levels.level((chunk + 1) * 2400)
        self.assertLessEqual(len(levels.windows), 256)
        self.assertLess(len(levels.pending), 960)
