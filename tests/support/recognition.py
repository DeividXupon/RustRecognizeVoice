"""Synthetic fixtures for transcription scenarios."""

from xupon.voice_interaction.speech_input.transcription import (
    CommandCapture,
    VAD_FRAME_BYTES,
)


SILENCE = bytes(VAD_FRAME_BYTES)


VOICE = b"\x01\x00" * (VAD_FRAME_BYTES // 2)


NOISE = b"\x02\x00" * (VAD_FRAME_BYTES // 2)


class TaggedVad:
    def reset(self):
        pass

    def probability(self, frame):
        return {SILENCE: 0.0, VOICE: 0.95, NOISE: 0.7}[frame]


def capture():
    return CommandCapture(TaggedVad())


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.audio = bytearray()
        self.finished = self.cancelled = False

    def send(self, pcm):
        self.audio.extend(pcm)

    def finish(self):
        self.finished = True

    def cancel(self):
        self.cancelled = True


class FakeApi:
    def __init__(self):
        self.streams = []

    def open_stream(self, callback):
        stream = FakeStream(callback)
        self.streams.append(stream)
        return stream
