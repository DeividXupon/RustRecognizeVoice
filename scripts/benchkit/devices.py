"""Pace synthetic PCM at the native device boundary and observe playback acknowledgements."""

from __future__ import annotations

import os
import time
from pathlib import Path

import numpy as np

from benchkit.catalog import ASSETS
from benchkit.signals import mark
from xupon.voice_interaction.speech_output.chime import chime_pcm
from xupon.voice_interaction.devices.ports import FloatSamples
from xupon.voice_interaction.speech_output.playback import (
    AudioEnvelope,
    Playback,
    WindowsPlayback,
    play_wav,
)


def stimulus() -> bytes:
    """Leave time between wake and command so the real detector can start capture."""
    return (
        (ASSETS / "wake.s16le").read_bytes()
        + bytes(16000)
        + (ASSETS / "command.s16le").read_bytes()
    )


class ReplayInput:
    """Deliver 20 ms mono blocks with the production PortAudio queue capacity."""

    name = "Benchmark input"
    sample_rate = 16000
    block = 320

    def __init__(self, device: int | None) -> None:
        """Start an independent sample clock and load only the public input sequence."""
        self.audio = np.frombuffer(stimulus(), dtype="<i2").astype(np.float32) / 32768
        self.silence = np.zeros(self.block, dtype=np.float32)
        self.start_file = Path(os.environ["XUPON_BENCH_CONTROL"]) / "stimulate"
        self.index = len(self.audio)
        self.origin = time.monotonic()
        self.tick = 0

    def read(self, timeout: float) -> FloatSamples:
        """Drain scheduled samples in order and count input lost beyond the bounded queue."""
        self.tick += 1
        remaining = self.origin + self.tick * 0.02 - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)
        drops = int(-remaining / 0.02) - 128
        if drops > 0:
            mark("input_lost", drops * self.block)
            self.tick += drops
            self.index += drops * self.block
        if self.start_file.exists():
            self.start_file.unlink()
            self.index = 0
            mark("stimulus")
        if self.index >= len(self.audio):
            return self.silence
        block = self.audio[self.index : self.index + self.block]
        self.index += len(block)
        if self.index >= len(self.audio):
            mark("speech_end")
            return np.pad(block, (0, self.block - len(block)))
        return block

    def close(self) -> None:
        """The replay source owns no persistent device handles."""


class ReplayCue:
    """Consume the real listening cue on a software clock without opening a sound device."""

    def __init__(self) -> None:
        """Generate the production mono PCM once, as the local audio backend does."""
        self.duration = len(chime_pcm(16_000)) / (2 * 16_000)

    def prepare(self) -> None:
        """Construction completes PCM preparation."""

    def play(self) -> None:
        """Acknowledge the cue after its sample duration on the worker's playback thread."""
        time.sleep(self.duration)

    def close(self) -> None:
        """The replay cue owns no device handles."""


class PacedOutput:
    """Consume the actual synthesized WAV on a software sample clock."""

    def __init__(self, pcm: FloatSamples, rate: int, force_pulse: bool = False) -> None:
        """Consume the PCM already decoded and validated by the production WAV player."""
        self.envelope = AudioEnvelope(pcm, rate)
        self.started = time.monotonic()
        self.stopped = False

    @property
    def position_seconds(self) -> float:
        """Return the simulated device playback cursor in seconds."""
        return time.monotonic() - self.started

    @property
    def active(self) -> bool:
        """Indicate that there is still reply audio to play."""
        return not self.stopped and self.position_seconds < self.envelope.duration

    @property
    def voice_level(self) -> float:
        """Use the production voice-meter envelope at the current device position."""
        return self.envelope.at(self.position_seconds)

    def completion_error(self) -> str | None:
        """The synthetic device consumes validated local PCM only."""
        return None

    def stop(self) -> None:
        """Acknowledge that the software sink has stopped consuming the reply."""
        self.stopped = True


def observed_output(path: Path, backend: str) -> Playback | WindowsPlayback:
    """Time the production WAV player and its actual stop or drain acknowledgement."""
    selected = "system" if os.environ["XUPON_BENCH_AUDIO"] == "replay" else backend
    player = play_wav(path, selected)
    mark("output_start")
    stop = player.stop

    def observed_stop() -> None:
        """Mark cancellation only when the player still had pending audio before stopping."""
        active = player.active
        stop()
        mark("output_interrupted" if active else "output_drained")

    setattr(player, "stop", observed_stop)
    return player
