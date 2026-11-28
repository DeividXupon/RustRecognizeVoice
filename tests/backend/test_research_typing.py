"""Pesquisa: efeito em loop cede imediatamente à fala, sem sobreposição."""

import asyncio
from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock
import wave

from xupon.voice_interaction.turns.pipeline import Metrics, ResponseRuntime, Turn
from test_pipeline import FakeHost, Voice, wait_until
from test_tts import FakePlayer, wav
from xupon.voice_interaction.speech_output.legacy import VoiceWorker
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


def write_wav(path, value):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(struct.pack("<h", value) * 2400)


def bank_at(folder):
    clips = []
    for name, value, purpose in (("ordinary", 1000, "waiting"), ("research", 2000, "research")):
        path = folder / (name + ".wav")
        write_wav(path, value)
        clips.append(dict(id=name, label=name, path=path, purpose=purpose))
    path = folder / "typing-source.wav"
    write_wav(path, 10000)
    return WaitingAudioBank(clips, delay_s=0, research_loop=dict(
        id="typing", label="Pesquisando · digitando…", path=path, gain=.22, purpose="research_loop"))


class ResearchAnswers:
    def __init__(self):
        self.release = threading.Event()
        self.fail = threading.Event()
        self.failed = threading.Event()

    async def stream(self, question, _history):
        if question != "novo":
            yield dict(event="research", phase="searching", query="Pesquisa de teste")
            while not self.release.is_set():
                if self.fail.is_set() and not self.failed.is_set():
                    self.failed.set()
                    yield dict(event="research", phase="error", message="Pesquisa indisponível")
                await asyncio.sleep(.005)
        yield "Resposta pesquisada."

    async def aclose(self):
        pass


class StreamingTypingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.directory = Path(self.folder.name)
        self.events = []
        self.bank = bank_at(self.directory)
        self.host = FakeHost()
        self.answers = ResearchAnswers()
        self.runtime = ResponseRuntime(self.host, self.answers, Voice(), self.bank,
                                       lambda event, **fields: self.events.append(dict(event=event, **fields)))
        self.addCleanup(lambda: self.runtime.close() if self.runtime.thread.is_alive() else None)

    def start(self, request_id=1, text="pergunta"):
        turn = Turn(request_id, text, [], Metrics(request_id, str(self.directory / "metrics.jsonl")))
        self.runtime.start(turn)
        return turn

    def typing_started(self):
        return any(e.get("message") == "Pesquisando · digitando…" for e in self.events)

    def done(self, request_id=1):
        return any(e["event"] == "voice" and e.get("phase") == "done" and e["id"] == request_id
                   for e in self.events)

    def test_typing_repeats_quietly_without_voice_meter_and_yields_to_final_audio(self):
        turn = self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        marker = len(self.events)
        self.assertTrue(wait_until(lambda: len([tid for tid, _ in self.host.writes if tid == typing_id]) >= 5))
        self.assertFalse(turn.preset_committed)
        self.assertFalse(any(e["event"] == "voice_level" for e in self.events[marker:]))
        loop_audio = b"".join(pcm for tid, pcm in self.host.writes if tid == typing_id)
        self.assertEqual(loop_audio, struct.pack("<h", 2200) * (len(loop_audio) // 2))
        self.answers.release.set()
        self.assertTrue(wait_until(self.done))
        self.assertEqual(len(self.host.begins), 4)
        self.assertIn(typing_id, self.host.cancels)
        self.assertIsNone(self.host.active)
        self.assertFalse(any(e.get("phase") == "error" for e in self.events))
        final_id = self.host.begins[-1]
        self.assertTrue(all(pcm == b"\x01\x00" * 2400 for tid, pcm in self.host.writes if tid == final_id))

    def test_space_stops_typing_but_answer_text_still_completes(self):
        self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.runtime.stop_voice()
        self.assertTrue(wait_until(lambda: typing_id in self.host.cancels))
        self.answers.release.set()
        self.assertTrue(wait_until(lambda: any(e["event"] == "answer" and e.get("phase") == "done"
                                              for e in self.events)))
        self.assertEqual(len(self.host.begins), 3)
        self.assertIsNone(self.host.active)

    def test_new_turn_cancels_old_loop_without_late_restart(self):
        old = self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.start(2, "novo")
        self.assertTrue(wait_until(lambda: self.done(2)))
        self.assertTrue(old.cancelled)
        self.assertIn(typing_id, self.host.cancels)
        self.assertEqual(len(self.host.begins), 4)
        self.assertEqual(self.host.begins[-1] >> 32, 2)

    def test_research_error_stops_loop_before_fallback_text_is_ready(self):
        self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.answers.fail.set()
        self.assertTrue(wait_until(lambda: typing_id in self.host.cancels))
        self.assertFalse(self.answers.release.is_set())
        self.assertIsNone(self.host.active)
        self.answers.release.set()
        self.assertTrue(wait_until(self.done))

    def test_quick_answer_does_not_start_typing(self):
        self.bank.delay_s = .1
        self.answers.release.set()
        self.start()
        self.assertTrue(wait_until(self.done))
        self.assertFalse(self.typing_started())
        self.assertEqual(len(self.host.begins), 1)

    def test_shutdown_stops_native_loop_and_releases_output(self):
        self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.runtime.close()
        self.assertIn(typing_id, self.host.cancels)
        self.assertIsNone(self.host.active)
        self.assertFalse(self.runtime.thread.is_alive())


class LegacyTypingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.bank = bank_at(Path(self.folder.name))
        self.events = []
        self.players = []
        self.paths = []
        self.typing_ready = threading.Event()

        def play(path, _backend):
            if self.players:
                self.assertTrue(self.players[-1].stopped.is_set())
            player = FakePlayer()
            self.paths.append(path)
            self.players.append(player)
            if path.name in ("ordinary.wav", "research.wav"):
                player.active = False
            elif path.name == "typing.wav":
                player.voice_level = -12.0  # Um efeito nunca vira animação de fala.
                with wave.open(str(path), "rb") as source:
                    self.assertEqual(source.getnframes(), 120 * 24000)
                    self.assertEqual(source.readframes(1), struct.pack("<h", 2200))
                self.typing_ready.set()
            return player

        self.worker = VoiceWorker(Mock(synthesize=Mock(return_value=wav())),
                                  lambda event, **fields: self.events.append(dict(event=event, **fields)),
                                  player_factory=play, waiting_bank=self.bank)
        self.addCleanup(self.worker.close)

    def begin_typing(self):
        self.worker.begin(1)
        self.worker.note_research(1, "searching")
        self.assertTrue(self.typing_ready.wait(2))
        self.assertTrue(wait_until(lambda: self.worker.output_active.is_set()))
        self.worker.poll()
        return self.players[-1], self.paths[-1]

    def test_loop_stops_for_final_voice_and_temporary_audio_is_removed(self):
        typing, path = self.begin_typing()
        self.assertTrue(self.worker.muted)
        self.assertFalse(any(e["event"] == "voice_level" for e in self.events))
        self.worker.start(1, "Resposta final.")
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: len(self.players) == 4))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.players[-1].active = False
        self.assertTrue(wait_until(lambda: not self.worker.output_active.is_set()))
        self.worker.poll()
        self.assertEqual(self.events[-1]["phase"], "done")

    def test_research_failure_stops_loop_without_waiting_for_an_answer(self):
        typing, path = self.begin_typing()
        self.worker.note_research(1, "error")
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.assertEqual(len(self.players), 3)
        self.assertFalse(self.worker.output_active.is_set())

    def test_cancel_stops_loop_without_voice_meter_or_late_completion(self):
        typing, path = self.begin_typing()
        self.worker.cancel(notify=True)
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.worker.poll()
        self.assertEqual(self.events[-1]["phase"], "cancelled")
        self.assertFalse(any(e["event"] == "voice_level" for e in self.events))


if __name__ == "__main__":
    unittest.main()
