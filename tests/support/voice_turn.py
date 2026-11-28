"""Shared setup for the pipeline scenarios."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xupon.voice_interaction.turns.pipeline import Conversation, SpeechOnset
from xupon.conversation.memory import ConversationMemory
from tests.support.recognition import FakeApi, TaggedVad, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from tests.support.turns import FakeHost, FakeRuntime


class ConversationFixture(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.events, self.clock = [], [0.0]
        self.patch = patch(
            "xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.api = FakeApi()
        self.host = FakeHost()
        self.speaker_api = type(
            "SpeakerApi",
            (),
            {
                "identify": lambda api, pcm, cancelled=None: dict(
                    phase="known", speaker_id="locutor-teste", message=""
                )
            },
        )()

        def factory(api, emit, smart_turn):
            # Use real capture and fake STT here. Separate tests cover semantic detection.
            return CommandTranscriber(api, emit, capture, clock=lambda: self.clock[0])

        config = dict(
            followup_seconds=10,
            audio_queue_chunks=4,
            metrics_file=str(Path(self.folder.name) / "metrics.jsonl"),
        )
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.conversation = Conversation(
            lambda event, **fields: self.events.append(dict(event=event, **fields)),
            self.host,
            self.api,
            answers=object(),
            voice=object(),
            config=config,
            clock=lambda: self.clock[0],
            transcriber_factory=factory,
            onset=SpeechOnset(TaggedVad()),
            speaker_api=self.speaker_api,
            memory=self.memory,
        )
        self.addCleanup(self.conversation.close)

    def complete_input(self, question="Pergunta"):
        self.conversation.transcriber._complete("done", text=question)

    def complete_reply(self, text="Resposta"):
        c = self.conversation
        c._publish("answer", id=c.id, phase="done", text=text)
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()
