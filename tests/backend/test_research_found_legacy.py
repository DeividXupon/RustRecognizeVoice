"""Avisos locais de fonte encontrada precedem a resposta legacy, sem sobreposição."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from test_research_typing import bank_at, write_wav
from test_tts import FakePlayer, wait_until, wav
from xupon.voice_interaction.speech_output.legacy import VoiceWorker, has_research_sources
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank

SOURCES = [{"title": "Fonte de teste", "url": "https://example.com/source"}]


class FoundLegacyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.directory = Path(self.folder.name)
        original = bank_at(self.directory)
        found = self.directory / "found.wav"
        write_wav(found, 3000)
        self.bank = WaitingAudioBank(original.clips + original._research_clips + [dict(
            id="found", label="Achei!", path=found, purpose="research_found")],
            delay_s=0, research_loop=original.research_loop())
        self.events, self.plays = [], []
        self.hold = {"found.wav", "voice.wav", "typing.wav"}
        self.fail_found = False
        self.synthesis_release = threading.Event()
        self.synthesis_release.set()

        def synthesize(_text, _cancelled):
            self.synthesis_release.wait(2)
            return wav()

        def play(path, _backend):
            if self.plays:
                self.assertTrue(self.plays[-1][1].stopped.is_set(), "Saídas sobrepostas")
            if self.fail_found and path.name == "found.wav":
                raise RuntimeError("fake playback failure")
            player = FakePlayer()
            player.active = path.name in self.hold
            if path.name == "found.wav":
                player.voice_level = -18.0
            self.plays.append((path.name, player))
            return player

        self.worker = VoiceWorker(Mock(synthesize=synthesize),
                                  lambda event, **fields: self.events.append(dict(event=event, **fields)),
                                  player_factory=play, waiting_bank=self.bank)
        self.addCleanup(self.worker.close)
        self.addCleanup(self.synthesis_release.set)

    def names(self):
        return [name for name, _ in self.plays]

    def wait_play(self, name, count=1):
        self.assertTrue(wait_until(lambda: self.names().count(name) >= count), self.names())
        return [player for played_name, player in self.plays if played_name == name][count - 1]

    def test_quick_research_announces_once_before_final_even_without_waiting_intro(self):
        self.bank.delay_s = 1
        self.worker.begin(1)
        self.worker.note_research(1, "done", SOURCES)
        self.worker.note_research(1, "done", SOURCES)
        found = self.wait_play("found.wav")
        self.worker.start(1, "Resposta final.")
        self.assertTrue(wait_until(self.worker.request.ready.is_set))
        self.assertEqual(self.names(), ["found.wav"])
        self.assertFalse(self.worker.request.found_done.is_set())
        self.assertTrue(wait_until(lambda: self.worker.latest_level is not None))
        self.worker.poll()
        self.assertTrue(any(e["event"] == "voice_level" and e["playing"] for e in self.events))
        found.active = False
        final = self.wait_play("voice.wav")
        self.assertTrue(self.worker.request.found_done.is_set())
        self.assertEqual(self.names(), ["found.wav", "voice.wav"])
        final.active = False

    def test_found_interrupts_typing_and_resumes_it_until_final_synthesis_is_ready(self):
        self.worker.begin(1)
        self.worker.note_research(1, "searching")
        typing = self.wait_play("typing.wav")
        self.worker.note_research(1, "done", SOURCES)
        found = self.wait_play("found.wav")
        self.assertTrue(typing.stopped.is_set())
        self.synthesis_release.clear()
        self.worker.start(1, "Resposta final.")
        found.active = False
        resumed = self.wait_play("typing.wav", 2)
        self.assertTrue(found.stopped.is_set())
        self.synthesis_release.set()
        self.wait_play("voice.wav")
        self.assertTrue(resumed.stopped.is_set())
        self.assertEqual(self.names().count("found.wav"), 1)

    def test_committed_spoken_preset_finishes_before_found_ack(self):
        self.hold.add("ordinary.wav")
        self.worker.begin(1)
        ordinary = self.wait_play("ordinary.wav")
        self.worker.note_research(1, "done", SOURCES)
        self.worker.start(1, "Resposta.")
        self.assertTrue(wait_until(self.worker.request.ready.is_set))
        self.assertEqual(self.names(), ["ordinary.wav"])
        ordinary.active = False
        found = self.wait_play("found.wav")
        self.assertEqual(self.names(), ["ordinary.wav", "found.wav"])
        found.active = False
        self.wait_play("voice.wav")
        self.assertNotIn("research.wav", self.names())

    def test_cancel_found_stops_player_and_releases_final_gate_without_late_done(self):
        self.bank.delay_s = 1
        self.worker.begin(1)
        self.worker.note_research(1, "done", SOURCES)
        found = self.wait_play("found.wav")
        request = self.worker.request
        self.worker.start(1, "Resposta.")
        self.worker.cancel(notify=True)
        self.assertTrue(found.stopped.wait(1))
        self.assertTrue(request.found_done.is_set())
        self.worker.poll()
        self.assertNotIn("voice.wav", self.names())
        self.assertEqual(self.events[-1]["phase"], "cancelled")

    def test_new_turn_cancels_ack_and_old_done_never_restarts_it(self):
        self.bank.delay_s = 1
        self.worker.begin(1)
        self.worker.note_research(1, "done", SOURCES)
        found = self.wait_play("found.wav")
        self.worker.start(2, "Nova resposta.")
        self.wait_play("voice.wav")
        self.assertTrue(found.stopped.is_set())
        self.assertFalse(self.worker.note_research(1, "done", SOURCES))
        self.assertEqual(self.names().count("found.wav"), 1)

    def test_missing_or_broken_ack_does_not_block_final_voice(self):
        self.bank.delay_s = 1
        self.fail_found = True
        self.worker.begin(1)
        self.worker.note_research(1, "done", SOURCES)
        self.worker.start(1, "Resposta.")
        final = self.wait_play("voice.wav")
        self.assertTrue(self.worker.request.found_done.is_set())
        final.active = False
        self.assertTrue(wait_until(lambda: not self.worker.output_active.is_set()))
        self.worker.cancel()
        self.bank._research_found_clips = []
        self.worker.begin(2)
        self.worker.note_research(2, "done", SOURCES)
        self.worker.start(2, "Outra resposta.")
        self.wait_play("voice.wav", 2)

    def test_only_completed_research_with_sources_can_announce_and_close_releases_threads(self):
        self.bank.delay_s = 1
        self.worker.begin(1)
        for phase, sources in (("searching", SOURCES), ("error", SOURCES), ("done", []),
                               ("done", [{"url": "file:///tmp/private"}])):
            self.worker.note_research(1, phase, sources)
            self.assertFalse(self.worker.request.research_found.is_set())
        self.worker.start(1, "Resposta direta.")
        self.wait_play("voice.wav")
        self.worker.note_research(1, "done", SOURCES)
        self.assertFalse(self.worker.request.research_found.is_set())
        self.worker.close()
        self.assertTrue(all(not thread.is_alive() for thread in
                            (self.worker.thread, self.worker.waiting_thread, self.worker.found_thread)))
        self.assertNotIn("found.wav", self.names())

    def test_source_guard_requires_http_url_with_host(self):
        for invalid in (None, "url", {}, [], [None], [{"url": "https://"}],
                        [{"url": "file:///tmp/a"}], [{"url": "https://["}]):
            self.assertFalse(has_research_sources(invalid))
        self.assertTrue(has_research_sources(SOURCES))


class FoundWorkerIntegrationTests(unittest.TestCase):
    def test_completed_research_sources_reach_voice_worker(self):
        import xupon.bootstrap.worker as worker
        from test_worker_stt import WorkerSpeechTests
        with WorkerSpeechTests().environment("legacy") as env:
            worker.listen(env.args)
            callback = env.answer_worker.call_args.args[1]
            callback("research", id=7, phase="done", sources=SOURCES)
            env.legacy_voice_worker.return_value.note_research.assert_called_once_with(
                7, "done", sources=SOURCES)


if __name__ == "__main__":
    unittest.main()
