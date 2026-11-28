"""Confirm speech onset before opening a follow-up recognition stream."""

from __future__ import annotations

from xupon.voice_interaction.capture.ports import VoiceActivityDetector


class SpeechOnset:
    """Detect sustained speech before opening a follow-up turn."""

    def __init__(self, vad: VoiceActivityDetector | None = None) -> None:
        """Use a fresh Silero detector unless a caller supplies one."""
        from xupon.voice_interaction.capture.silero import SileroVad
        self.vad = vad or SileroVad()
        self.reset()

    def reset(self) -> None:
        """Discard partial frames and recurrent context from the previous listening window."""
        self.vad.reset()
        self.pending = bytearray()
        self.candidate_ms = 0

    def feed(self, pcm: bytes) -> bool:
        """Require three consecutive 32 ms frames at or above 0.6 to reject brief noise spikes."""
        self.pending.extend(pcm)
        while len(self.pending) >= 1024:
            frame = bytes(self.pending[:1024])
            del self.pending[:1024]
            self.candidate_ms = self.candidate_ms + 32 if self.vad.probability(frame) >= .6 else 0
            if self.candidate_ms >= 96:
                return True
        return False
