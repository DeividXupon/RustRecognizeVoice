"""Shared setup for the transcription scenarios."""

import unittest
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from tests.support.recognition import capture, FakeApi


class FlowFixture(unittest.TestCase):
    def make_transcriber(self):
        api, events, clock = FakeApi(), [], [0.0]
        transcriber = CommandTranscriber(
            api,
            lambda event, **fields: events.append(dict(event=event, **fields)),
            capture,
            clock=lambda: clock[0],
        )
        return transcriber, api, events, clock

    @staticmethod
    def beeps(events):
        return [event for event in events if event["event"] == "waiting_beep"]
