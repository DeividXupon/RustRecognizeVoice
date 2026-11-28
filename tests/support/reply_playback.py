"""Shared setup for the pipeline scenarios."""

from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave
from xupon.voice_interaction.turns.pipeline import Metrics, ResponseRuntime, Turn
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank
from tests.support.turns import PCM, wait_until, gate, FakeHost, Answers, Voice


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.events = []
        loader = patch(
            "xupon.voice_interaction.turns.response.load_error_clip", return_value=None
        )
        loader.start()
        self.addCleanup(loader.stop)

    def create(self, host=None, answers=None, voice=None, bank=None, queue_chunks=40):
        host = host or FakeHost()
        answers = answers or Answers()
        voice = voice or Voice()
        runtime = ResponseRuntime(
            host,
            answers,
            voice,
            bank,
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
            queue_chunks=queue_chunks,
        )
        self.addCleanup(lambda: runtime.close() if runtime.thread.is_alive() else None)
        return runtime, host, answers, voice

    def turn(self, request_id=1, text="pedido"):
        return Turn(
            request_id,
            text,
            [],
            Metrics(request_id, str(Path(self.folder.name) / "metrics.jsonl")),
        )

    def has(self, event, phase=None, request_id=1):
        return any(
            e["event"] == event
            and e.get("id") == request_id
            and (phase is None or e.get("phase") == phase)
            for e in self.events
        )

    def bank(self, delay=0, research=False):
        path = Path(self.folder.name) / "preset.wav"
        with wave.open(str(path), "wb") as writer:
            writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            writer.writeframes(PCM)
        clips = [dict(id="hmm", label="Hmm…", path=path)]
        if research:
            clips.append(
                dict(
                    id="research",
                    purpose="research",
                    path=path,
                    label="Vou ampliar meus conhecimentos sobre isso na internet.",
                )
            )
        return WaitingAudioBank(clips, delay)

    def failing_answers(self):
        class Failing(Answers):
            async def stream(self, question, history):
                raise RuntimeError("private provider detail")
                yield ""

        return Failing()

    def failed_reply_during_preset(self, failure):
        release = threading.Event()

        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                if failure == "llm":
                    raise RuntimeError("Falha simulada do LLM")
                yield "Resposta escrita disponível."

        class VoiceFailsBeforeAudio(Voice):
            async def stream(self, text):
                async for part in text:
                    raise RuntimeError("Falha simulada antes do primeiro PCM")
                if False:
                    yield PCM

        runtime, host, _, _ = self.create(
            host=FakeHost(False),
            answers=DelayedAnswers(),
            voice=VoiceFailsBeforeAudio(),
            bank=self.bank(),
        )
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        preset_id = host.begins[0]
        self.assertTrue(wait_until(lambda: preset_id in host.finishes))
        release.set()
        self.assertTrue(
            wait_until(
                lambda: self.has("answer" if failure == "llm" else "voice", "error")
            )
        )
        self.assertEqual(host.active, preset_id)
        self.assertNotIn(preset_id, host.cancels)
        self.assertFalse(self.has("_response_complete"))
        return runtime, host, preset_id
