"""Check the cancellable source-found cue that precedes a spoken reply."""

import asyncio
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from xupon.voice_interaction.turns.pipeline import Metrics, ResponseRuntime, Turn
from tests.support.turns import FakeHost, Voice, wait_until
from tests.support.research_audio import write_wav
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


class SourceAnswers:
    def __init__(self):
        self.found = threading.Event()
        self.answer = threading.Event()
        self.phase = "done"
        self.sources = [dict(title="Fonte", url="https://example.com")]
        self.duplicate = False

    async def stream(self, question, history):
        if question != "novo":
            yield dict(event="research", phase="searching")
            while not self.found.is_set():
                await asyncio.sleep(0.005)
            yield dict(event="research", phase=self.phase, sources=self.sources)
            if self.duplicate:
                yield dict(event="research", phase=self.phase, sources=self.sources)
            while not self.answer.is_set():
                await asyncio.sleep(0.005)
        yield "Resposta final."

    async def aclose(self):
        pass


class HoldFoundHost(FakeHost):
    def __init__(self):
        super().__init__()
        self.acknowledgements = []
        self.hold_found = True
        self.hold_ordinary = False

    def finish_output(self, turn_id):
        first = next((pcm for ident, pcm in self.writes if ident == turn_id), b"")
        if first[:2] == struct.pack("<h", 3000):
            self.acknowledgements.append(turn_id)
            with self.lock:
                self.finishes.append(turn_id)
            if not self.hold_found:
                self.drain(turn_id)
        elif self.hold_ordinary and first[:2] == struct.pack("<h", 1000):
            with self.lock:
                self.finishes.append(turn_id)
        else:
            super().finish_output(turn_id)


class ResearchFoundTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name)
        clips = []
        for ident, value, purpose in (
            ("ordinary", 1000, "waiting"),
            ("research", 2000, "research"),
            ("found", 3000, "research_found"),
        ):
            path = self.folder / (ident + ".wav")
            write_wav(path, value)
            clips.append(dict(id=ident, path=path, label=ident, purpose=purpose))
        self.found_path = self.folder / "found.wav"
        path = self.folder / "background.wav"
        write_wav(path, 10000)
        self.bank = WaitingAudioBank(
            clips,
            delay_s=0,
            research_loop=dict(
                id="background",
                path=path,
                label="Digitando e cantarolando",
                gain=0.22,
                purpose="research_loop",
            ),
        )
        self.host = HoldFoundHost()
        self.answers = SourceAnswers()
        self.voice = Voice()
        self.events = []
        self.runtime = ResponseRuntime(
            self.host,
            self.answers,
            self.voice,
            self.bank,
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
        )
        self.addCleanup(
            lambda: self.runtime.close() if self.runtime.thread.is_alive() else None
        )

    def start(self, ident=1, question="pesquisa"):
        turn = Turn(
            ident, question, [], Metrics(ident, str(self.folder / "metrics.jsonl"))
        )
        self.runtime.start(turn)
        return turn

    def done(self, ident=1):
        return any(
            event["event"] == "voice"
            and event.get("phase") == "done"
            and event["id"] == ident
            for event in self.events
        )

    def backgrounds(self):
        return [
            ident
            for ident in self.host.begins
            if any(
                tid == ident and pcm[:2] == struct.pack("<h", 2200)
                for tid, pcm in self.host.writes
            )
        ]

    def test_quick_found_plays_once_before_ready_response_and_skips_late_intro(
        self,
    ) -> None:
        """Given a streaming turn receiving research results,
        When sources arrive quickly before the final reply,
        Then one acknowledgement precedes reply audio and the late intro is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L102-L120
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.answers.answer.set()
        self.answers.duplicate = True
        turn = self.start()
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        self.assertTrue(wait_until(turn.ready.is_set))
        self.assertEqual(len(self.host.begins), 1)
        self.assertFalse(self.done())
        self.assertTrue(
            wait_until(
                lambda: any(
                    event["event"] == "voice_level" and event["playing"]
                    for event in self.events
                )
            )
        )
        self.host.drain(self.host.acknowledgements[0])
        self.assertTrue(wait_until(self.done))
        self.assertEqual(len(self.host.acknowledgements), 1)
        self.assertEqual(len(self.host.begins), 2)
        labels = [
            event.get("message")
            for event in self.events
            if event.get("phase") == "waiting"
        ]
        self.assertEqual(labels, ["found"])
        self.assertLess(
            turn.metrics.marks["research_found_drained"],
            turn.metrics.marks["reply_started"],
        )

    def test_found_interrupts_background_then_resumes_until_answer_audio(self) -> None:
        """Given a streaming turn receiving research results,
        When sources arrive during background audio,
        Then the acknowledgement interrupts the loop and the loop can resume until reply audio.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L122-L140
        """
        turn = self.start()
        self.assertTrue(wait_until(lambda: len(self.backgrounds()) == 1))
        first = self.backgrounds()[0]
        self.answers.found.set()
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        self.assertIn(first, self.host.cancels)
        found_id = self.host.acknowledgements[0]
        self.assertEqual(self.host.active, found_id)
        self.host.drain(found_id)
        self.assertTrue(wait_until(lambda: len(self.backgrounds()) == 2))
        second = self.backgrounds()[1]
        self.assertFalse(turn.ready.is_set())
        self.answers.answer.set()
        self.assertTrue(wait_until(self.done))
        self.assertIn(second, self.host.cancels)
        self.assertEqual(len(self.host.acknowledgements), 1)
        self.assertEqual(len(self.host.begins), 6)
        self.assertIsNone(self.host.active)

    def test_found_waits_for_committed_speech_without_starting_research_intro(
        self,
    ) -> None:
        """Given a streaming turn receiving research results,
        When a spoken preset is already playing,
        Then it drains before the acknowledgement and no research intro starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L142-L159
        """
        self.host.hold_ordinary = True
        turn = self.start()
        self.assertTrue(wait_until(lambda: self.host.finishes))
        ordinary_id = self.host.begins[0]
        self.answers.found.set()
        self.answers.answer.set()
        self.assertTrue(wait_until(turn.ready.is_set))
        self.assertEqual(len(self.host.begins), 1)
        self.assertNotIn(ordinary_id, self.host.cancels)
        self.assertTrue(turn.preset_committed)
        self.host.drain(ordinary_id)
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        self.host.drain(self.host.acknowledgements[0])
        self.assertTrue(wait_until(self.done))
        self.assertEqual(len(self.host.begins), 3)
        labels = [
            event.get("message")
            for event in self.events
            if event.get("phase") == "waiting"
        ]
        self.assertEqual(labels, ["ordinary", "found"])

    def test_failure_or_missing_valid_sources_never_announces_found(self) -> None:
        """Given a streaming turn receiving research results,
        When research fails or has no valid sources,
        Then no source-found announcement plays.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L161-L172
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.answers.answer.set()
        for ident, (phase, sources) in enumerate(
            (
                ("error", [dict(url="https://example.com")]),
                ("done", []),
                ("done", [dict(url="file:///tmp/source")]),
                ("done", [dict(title="sem URL")]),
            ),
            1,
        ):
            with self.subTest(phase=phase, sources=sources):
                self.answers.phase, self.answers.sources = phase, sources
                self.start(ident)
                self.assertTrue(wait_until(lambda: self.done(ident)))
                self.assertEqual(self.host.acknowledgements, [])

    def test_space_cancels_acknowledgement_and_keeps_answer_text(self) -> None:
        """Given a streaming turn receiving research results,
        When space interrupts the acknowledgement,
        Then the cue stops and the written reply continues.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L174-L187
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.answers.answer.set()
        self.start()
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        found_id = self.host.acknowledgements[0]
        self.runtime.stop_voice()
        self.assertTrue(wait_until(lambda: found_id in self.host.cancels))
        self.assertTrue(
            wait_until(
                lambda: any(
                    event["event"] == "answer" and event.get("phase") == "done"
                    for event in self.events
                )
            )
        )
        self.assertEqual(len(self.host.begins), 1)
        self.assertFalse(self.done())
        self.assertIsNone(self.host.active)

    def test_new_turn_cancels_old_acknowledgement_without_late_restart(self) -> None:
        """Given a streaming turn receiving research results,
        When a new turn begins during the acknowledgement,
        Then old playback stops without restarting later.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L189-L201
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.answers.answer.set()
        old = self.start()
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        found_id = self.host.acknowledgements[0]
        self.start(2, "novo")
        self.assertTrue(wait_until(lambda: self.done(2)))
        self.assertTrue(old.cancelled)
        self.assertIn(found_id, self.host.cancels)
        self.assertEqual(len(self.host.begins), 2)
        self.assertEqual(self.host.begins[-1] >> 32, 2)

    def test_missing_acknowledgement_file_does_not_block_final_voice(self) -> None:
        """Given a streaming turn receiving research results,
        When the acknowledgement file is missing,
        Then final speech can still play.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L203-L212
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.answers.answer.set()
        self.found_path.unlink()
        self.start()
        self.assertTrue(wait_until(self.done))
        self.assertEqual(len(self.host.begins), 1)
        self.assertEqual(self.host.acknowledgements, [])
        self.assertTrue(any(event["event"] == "notice" for event in self.events))

    def test_shutdown_cancels_acknowledgement_and_releases_output(self) -> None:
        """Given a streaming turn receiving research results,
        When the runtime closes while acknowledging sources,
        Then playback stops and the device is released.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found.py#L214-L223
        """
        self.bank.delay_s = 1
        self.answers.found.set()
        self.start()
        self.assertTrue(wait_until(lambda: self.host.acknowledgements))
        found_id = self.host.acknowledgements[0]
        self.runtime.close()
        self.assertIn(found_id, self.host.cancels)
        self.assertIsNone(self.host.active)
        self.assertFalse(self.runtime.thread.is_alive())
