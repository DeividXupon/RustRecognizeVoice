import asyncio
import unittest

from xupon.adapters.audio.windows_host.client import AudioHostError
from xupon.voice_interaction.turns.state import Metrics, Turn
from xupon.voice_interaction.speech_output.output import AsyncOutput, PlaybackLevels, pcm_chunks
from test_pipeline import FakeHost


class ClockedHost(FakeHost):
    """Receber PCM não significa que o dispositivo já o reproduziu."""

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
            self.host, lambda event, **fields: self.events.append(dict(event=event, **fields)))
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.output.close()

    async def until(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(.005)

    async def play(self, pcm, meter=True, turn_id=1):
        turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
        task = asyncio.create_task(self.output.play(turn, pcm_chunks(pcm), lambda: None, meter=meter))
        self.tasks.append(task)
        await self.until(lambda: len(self.host.finishes) == len(self.tasks))
        return task, self.host.finishes[-1]

    async def report(self, output_id, kind, frames=0, **fields):
        before = len(self.events)
        self.host.events.put(dict(event=kind, turn_id=output_id, played_frames=frames, **fields))
        await self.until(lambda: self.host.events.empty())
        return self.events[before:]

    async def test_levels_follow_played_frames_not_download_and_reset_after_drain(self):
        # Três trechos baixados de uma vez, reproduzidos separadamente pelo relógio.
        task, output_id = await self.play(b"\x00\x40" * 2400 + bytes(4800) + b"\x00\x20" * 2400)
        self.assertEqual(self.events, [])
        first, = await self.report(output_id, "started", 480)
        self.assertEqual(first["id"], 1)
        self.assertTrue(first["playing"])
        self.assertAlmostEqual(first["level_db"], -6.02, places=2)
        silent, = await self.report(output_id, "progress", 2880)
        self.assertEqual(silent["level_db"], -90)
        quiet, = await self.report(output_id, "progress", 5280)
        self.assertAlmostEqual(quiet["level_db"], -12.04, places=2)
        stalled, = await self.report(output_id, "progress", 5280)
        self.assertEqual(stalled["level_db"], -90)
        await self.report(output_id, "drained", 7200)
        self.assertTrue(await task)
        self.assertEqual(self.events[-1], dict(event="voice_level", id=1, playing=False, level_db=-90))
        self.assertEqual(sum(not event["playing"] for event in self.events), 1)
        self.assertEqual(await self.report(output_id, "progress", 7200), [])

    async def test_cancel_clears_meter_and_old_progress_cannot_change_new_output(self):
        task, old_id = await self.play(b"\x00\x40" * 2400)
        await self.report(old_id, "started", 480)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.events[-1]["playing"])
        new_task, new_id = await self.play(b"\x00\x20" * 2400, turn_id=2)
        self.assertEqual(await self.report(old_id, "progress", 960), [])
        fresh, = await self.report(new_id, "started", 480)
        self.assertEqual(fresh["id"], 2)
        self.assertAlmostEqual(fresh["level_db"], -12.04, places=2)
        await self.report(new_id, "drained", 2400)
        self.assertTrue(await new_task)

    async def test_device_error_clears_meter(self):
        task, output_id = await self.play(b"\x00\x40" * 2400)
        await self.report(output_id, "started", 480)
        await self.report(output_id, "error", 480, message="Saída indisponível")
        with self.assertRaises(AudioHostError):
            await task
        self.assertFalse(self.events[-1]["playing"])
        self.assertIsNone(self.output.active_turn)

    async def test_chime_does_not_emit_voice_levels(self):
        task, output_id = await self.play(b"\x00\x40" * 2400, meter=False)
        await self.report(output_id, "started", 480)
        await self.report(output_id, "progress", 960)
        await self.report(output_id, "drained", 2400)
        self.assertTrue(await task)
        self.assertEqual(self.events, [])


class PlaybackEnvelopeTests(unittest.TestCase):
    def test_partial_network_packets_and_short_final_window_keep_correct_energy(self):
        levels = PlaybackLevels()
        pcm = b"\x00\x40" * 500
        for offset in range(0, len(pcm), 34):
            levels.feed(pcm[offset:offset + 34])
        self.assertAlmostEqual(levels.level(480), -6.02, places=2)
        self.assertAlmostEqual(levels.level(500), -6.02, places=2)
        self.assertEqual(levels.level(501), -90)

    def test_level_storage_stays_bounded_during_long_speech(self):
        levels = PlaybackLevels()
        for chunk in range(2000):
            levels.feed(b"\x00\x40" * 2400)
            levels.level((chunk + 1) * 2400)
        self.assertLessEqual(len(levels.windows), 256)
        self.assertLess(len(levels.pending), 960)


if __name__ == "__main__":
    unittest.main()
