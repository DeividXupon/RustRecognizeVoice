"""Synthetic fixtures for research typing scenarios."""

import asyncio
import struct
import threading
import wave
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank


def write_wav(path, value):
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(struct.pack("<h", value) * 2400)


def bank_at(folder):
    clips = []
    for name, value, purpose in (
        ("ordinary", 1000, "waiting"),
        ("research", 2000, "research"),
    ):
        path = folder / (name + ".wav")
        write_wav(path, value)
        clips.append(dict(id=name, label=name, path=path, purpose=purpose))
    path = folder / "typing-source.wav"
    write_wav(path, 10000)
    return WaitingAudioBank(
        clips,
        delay_s=0,
        research_loop=dict(
            id="typing",
            label="Pesquisando · digitando…",
            path=path,
            gain=0.22,
            purpose="research_loop",
        ),
    )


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
                    yield dict(
                        event="research", phase="error", message="Pesquisa indisponível"
                    )
                await asyncio.sleep(0.005)
        yield "Resposta pesquisada."

    async def aclose(self):
        pass
