"""Shared setup for the waiting audio scenarios."""

from pathlib import Path
import unittest
from unittest.mock import Mock
from tests.support.playback import FakePlayer, wav
from xupon.voice_interaction.speech_output.legacy import VoiceWorker
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


class WaitingFlowFixture(unittest.TestCase):
    def create(self, delay=0, api=None, factory=None, research=False):
        events = []
        player = FakePlayer()
        factory = factory or Mock(return_value=player)
        clips = [dict(id="hmm", label="Hmm…", path=Path("preset.wav"))]
        if research:
            clips.append(
                dict(
                    id="research",
                    purpose="research",
                    path=Path("research.wav"),
                    label="Vou ampliar meus conhecimentos sobre isso na internet.",
                )
            )
        bank = WaitingAudioBank(clips, delay)
        worker = VoiceWorker(
            api or Mock(synthesize=Mock(return_value=wav())),
            lambda event, **fields: events.append(fields),
            player_factory=factory,
            waiting_bank=bank,
        )
        self.addCleanup(worker.close)
        return worker, events, player, factory
