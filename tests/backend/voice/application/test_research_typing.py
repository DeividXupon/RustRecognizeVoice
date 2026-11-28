"""Check that looping research effects yield to speech immediately."""

from pathlib import Path
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock
import wave
from xupon.voice_interaction.turns.pipeline import Metrics, ResponseRuntime, Turn
from tests.support.turns import FakeHost, Voice, wait_until
from tests.support.playback import FakePlayer, wav
from xupon.voice_interaction.speech_output.legacy import VoiceWorker
from tests.support.research_audio import bank_at, ResearchAnswers


class StreamingTypingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.directory = Path(self.folder.name)
        self.events = []
        self.bank = bank_at(self.directory)
        self.host = FakeHost()
        self.answers = ResearchAnswers()
        self.runtime = ResponseRuntime(
            self.host,
            self.answers,
            Voice(),
            self.bank,
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
        )
        self.addCleanup(
            lambda: self.runtime.close() if self.runtime.thread.is_alive() else None
        )

    def start(self, request_id=1, text="pergunta"):
        turn = Turn(
            request_id,
            text,
            [],
            Metrics(request_id, str(self.directory / "metrics.jsonl")),
        )
        self.runtime.start(turn)
        return turn

    def typing_started(self):
        return any(e.get("message") == "Pesquisando · digitando…" for e in self.events)

    def done(self, request_id=1):
        return any(
            e["event"] == "voice" and e.get("phase") == "done" and e["id"] == request_id
            for e in self.events
        )

    def test_typing_repeats_quietly_without_voice_meter_and_yields_to_final_audio(
        self,
    ) -> None:
        """Given a streaming turn waiting on research,
        When typing audio loops before speech,
        Then it plays quietly without driving the voice meter and yields to the reply.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L82-L99
        """
        turn = self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        marker = len(self.events)
        self.assertTrue(
            wait_until(
                lambda: (
                    len([tid for tid, _ in self.host.writes if tid == typing_id]) >= 5
                )
            )
        )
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
        self.assertTrue(
            all(
                pcm == b"\x01\x00" * 2400
                for tid, pcm in self.host.writes
                if tid == final_id
            )
        )

    def test_space_stops_typing_but_answer_text_still_completes(self) -> None:
        """Given a streaming turn waiting on research,
        When space stops typing audio,
        Then the answer can still complete as text.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L101-L111
        """
        self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.runtime.stop_voice()
        self.assertTrue(wait_until(lambda: typing_id in self.host.cancels))
        self.answers.release.set()
        self.assertTrue(
            wait_until(
                lambda: any(
                    e["event"] == "answer" and e.get("phase") == "done"
                    for e in self.events
                )
            )
        )
        self.assertEqual(len(self.host.begins), 3)
        self.assertIsNone(self.host.active)

    def test_new_turn_cancels_old_loop_without_late_restart(self) -> None:
        """Given a streaming turn waiting on research,
        When a new turn starts during typing,
        Then the old loop stops without restarting later.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L113-L122
        """
        old = self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.start(2, "novo")
        self.assertTrue(wait_until(lambda: self.done(2)))
        self.assertTrue(old.cancelled)
        self.assertIn(typing_id, self.host.cancels)
        self.assertEqual(len(self.host.begins), 4)
        self.assertEqual(self.host.begins[-1] >> 32, 2)

    def test_research_error_stops_loop_before_fallback_text_is_ready(self) -> None:
        """Given a streaming turn waiting on research,
        When research errors before fallback text is ready,
        Then typing stops at the error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L124-L133
        """
        self.start()
        self.assertTrue(wait_until(self.typing_started))
        typing_id = self.host.begins[2]
        self.answers.fail.set()
        self.assertTrue(wait_until(lambda: typing_id in self.host.cancels))
        self.assertFalse(self.answers.release.is_set())
        self.assertIsNone(self.host.active)
        self.answers.release.set()
        self.assertTrue(wait_until(self.done))

    def test_quick_answer_does_not_start_typing(self) -> None:
        """Given a streaming turn waiting on research,
        When the final answer is ready quickly,
        Then typing never starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L135-L141
        """
        self.bank.delay_s = 0.1
        self.answers.release.set()
        self.start()
        self.assertTrue(wait_until(self.done))
        self.assertFalse(self.typing_started())
        self.assertEqual(len(self.host.begins), 1)

    def test_shutdown_stops_native_loop_and_releases_output(self) -> None:
        """Given a streaming turn waiting on research,
        When shutdown occurs while the loop plays,
        Then the native output is stopped and released.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L143-L150
        """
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
                player.voice_level = (
                    -12.0
                )  # A sound effect must never trigger speech animation.
                with wave.open(str(path), "rb") as source:
                    self.assertEqual(source.getnframes(), 120 * 24000)
                    self.assertEqual(source.readframes(1), struct.pack("<h", 2200))
                self.typing_ready.set()
            return player

        self.worker = VoiceWorker(
            Mock(synthesize=Mock(return_value=wav())),
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
            player_factory=play,
            waiting_bank=self.bank,
        )
        self.addCleanup(self.worker.close)

    def begin_typing(self):
        self.worker.begin(1)
        self.worker.note_research(1, "searching")
        self.assertTrue(self.typing_ready.wait(2))
        self.assertTrue(wait_until(lambda: self.worker.output_active.is_set()))
        self.worker.poll()
        return self.players[-1], self.paths[-1]

    def test_loop_stops_for_final_voice_and_temporary_audio_is_removed(self) -> None:
        """Given a batch research playback loop,
        When final voice is ready,
        Then the loop stops and temporary audio is removed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L192-L203
        """
        typing, path = self.begin_typing()
        self.assertTrue(self.worker.muted)
        self.assertFalse(any(e["event"] == "voice_level" for e in self.events))
        self.worker.start(1, "Resposta final.")
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: len(self.players) == 4))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.players[-1].active = False

        def finished() -> bool:
            # The playback thread releases audio before cleanup publishes the terminal event.
            self.worker.poll()
            return self.worker.request_id is None

        self.assertTrue(wait_until(finished))
        self.assertFalse(self.worker.output_active.is_set())
        self.assertEqual(self.events[-1]["phase"], "done")

    def test_research_failure_stops_loop_without_waiting_for_an_answer(self) -> None:
        """Given a batch research playback loop,
        When research fails before generating the answer,
        Then the loop stops at failure.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L205-L211
        """
        typing, path = self.begin_typing()
        self.worker.note_research(1, "error")
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.assertEqual(len(self.players), 3)
        self.assertFalse(self.worker.output_active.is_set())

    def test_cancel_stops_loop_without_voice_meter_or_late_completion(self) -> None:
        """Given a batch research playback loop,
        When playback is cancelled,
        Then the loop stops without a voice-meter update or late completion.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_typing.py#L213-L220
        """
        typing, path = self.begin_typing()
        self.worker.cancel(notify=True)
        self.assertTrue(typing.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not path.exists()))
        self.worker.poll()
        self.assertEqual(self.events[-1]["phase"], "cancelled")
        self.assertFalse(any(e["event"] == "voice_level" for e in self.events))
