"""Check ordering of local source-found cues and legacy reply audio."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock
from tests.support.research_audio import bank_at, write_wav
from tests.support.playback import FakePlayer, wait_until, wav
from xupon.voice_interaction.speech_output.legacy import (
    VoiceWorker,
    has_research_sources,
)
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
        self.bank = WaitingAudioBank(
            original.clips
            + original._research_clips
            + [dict(id="found", label="Achei!", path=found, purpose="research_found")],
            delay_s=0,
            research_loop=original.research_loop(),
        )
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
                self.assertTrue(
                    self.plays[-1][1].stopped.is_set(), "Saídas sobrepostas"
                )
            if self.fail_found and path.name == "found.wav":
                raise RuntimeError("fake playback failure")
            player = FakePlayer()
            player.active = path.name in self.hold
            if path.name == "found.wav":
                player.voice_level = -18.0
            self.plays.append((path.name, player))
            return player

        self.worker = VoiceWorker(
            Mock(synthesize=synthesize),
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
            player_factory=play,
            waiting_bank=self.bank,
        )
        self.addCleanup(self.worker.close)
        self.addCleanup(self.synthesis_release.set)

    def names(self):
        return [name for name, _ in self.plays]

    def wait_play(self, name, count=1):
        self.assertTrue(
            wait_until(lambda: self.names().count(name) >= count), self.names()
        )
        return [player for played_name, player in self.plays if played_name == name][
            count - 1
        ]

    def test_quick_research_announces_once_before_final_even_without_waiting_intro(
        self,
    ) -> None:
        """Given a batch voice turn waiting for research,
        When sources arrive before any waiting intro,
        Then the acknowledgement plays once before the final voice.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L63-L80
        """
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
        self.assertTrue(
            any(e["event"] == "voice_level" and e["playing"] for e in self.events)
        )
        found.active = False
        final = self.wait_play("voice.wav")
        self.assertTrue(self.worker.request.found_done.is_set())
        self.assertEqual(self.names(), ["found.wav", "voice.wav"])
        final.active = False

    def test_found_interrupts_typing_and_resumes_it_until_final_synthesis_is_ready(
        self,
    ) -> None:
        """Given a batch voice turn waiting for research,
        When sources arrive while typing audio loops,
        Then typing yields to the acknowledgement and can resume until speech is ready.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L82-L97
        """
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

    def test_committed_spoken_preset_finishes_before_found_ack(self) -> None:
        """Given a batch voice turn waiting for research,
        When a spoken preset is already committed,
        Then it finishes before the source acknowledgement starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L99-L112
        """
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

    def test_cancel_found_stops_player_and_releases_final_gate_without_late_done(
        self,
    ) -> None:
        """Given a batch voice turn waiting for research,
        When the user cancels an acknowledgement,
        Then the player stops and the final gate releases without a late completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L114-L126
        """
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

    def test_new_turn_cancels_ack_and_old_done_never_restarts_it(self) -> None:
        """Given a batch voice turn waiting for research,
        When a new turn supersedes the acknowledgement,
        Then an old completion cannot restart playback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L128-L137
        """
        self.bank.delay_s = 1
        self.worker.begin(1)
        self.worker.note_research(1, "done", SOURCES)
        found = self.wait_play("found.wav")
        self.worker.start(2, "Nova resposta.")
        self.wait_play("voice.wav")
        self.assertTrue(found.stopped.is_set())
        self.assertFalse(self.worker.note_research(1, "done", SOURCES))
        self.assertEqual(self.names().count("found.wav"), 1)

    def test_missing_or_broken_ack_does_not_block_final_voice(self) -> None:
        """Given a batch voice turn waiting for research,
        When the acknowledgement file is broken or missing,
        Then final speech is still delivered.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L139-L154
        """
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

    def test_only_completed_research_with_sources_can_announce_and_close_releases_threads(
        self,
    ) -> None:
        """Given a batch voice turn waiting for research,
        When research completes with or without sources and the worker closes,
        Then only sourced success can play the cue and shutdown releases its threads.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L156-L170
        """
        self.bank.delay_s = 1
        self.worker.begin(1)
        for phase, sources in (
            ("searching", SOURCES),
            ("error", SOURCES),
            ("done", []),
            ("done", [{"url": "file:///tmp/private"}]),
        ):
            self.worker.note_research(1, phase, sources)
            self.assertFalse(self.worker.request.research_found.is_set())
        self.worker.start(1, "Resposta direta.")
        self.wait_play("voice.wav")
        self.worker.note_research(1, "done", SOURCES)
        self.assertFalse(self.worker.request.research_found.is_set())
        self.worker.close()
        self.assertTrue(
            all(
                not thread.is_alive()
                for thread in (
                    self.worker.thread,
                    self.worker.waiting_thread,
                    self.worker.found_thread,
                )
            )
        )
        self.assertNotIn("found.wav", self.names())

    def test_source_guard_requires_http_url_with_host(self) -> None:
        """Given a batch voice turn waiting for research,
        When research reports malformed or non-web source links,
        Then only HTTP(S) URLs with a host qualify.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L172-L176
        """
        for invalid in (
            None,
            "url",
            {},
            [],
            [None],
            [{"url": "https://"}],
            [{"url": "file:///tmp/a"}],
            [{"url": "https://["}],
        ):
            self.assertFalse(has_research_sources(invalid))
        self.assertTrue(has_research_sources(SOURCES))


class FoundWorkerIntegrationTests(unittest.TestCase):
    def test_completed_research_sources_reach_voice_worker(self) -> None:
        """Given a batch worker producing research events,
        When a completed research result includes sources,
        Then the voice worker receives those sources for the correct turn.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_legacy.py#L180-L188
        """
        import xupon.bootstrap.worker as worker
        from tests.support.worker import worker_environment

        with worker_environment("legacy") as env:
            worker.listen(env.args)
            callback = env.answer_worker.call_args.args[1]
            callback("research", id=7, phase="done", sources=SOURCES)
            env.legacy_voice_worker.return_value.note_research.assert_called_once_with(
                7, "done", sources=SOURCES
            )
