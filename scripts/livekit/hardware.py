"""Local physical trials run on an explicitly selected device and installation."""

import asyncio
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from livekit.catalog import ROOT
from livekit.checks import Outcome, classify, require
from testkit.catalog import behavior


async def launch(device: str, game: str) -> None:
    """Release the worker-owned media session after checking the launch acknowledgement."""
    from xupon.adapters.media_control.opencode.client import OpenCodePlayTV

    client = OpenCodePlayTV()
    try:
        result = await client.execute(game, destination=device)
        require(result.get("status") in ("started", "starting", "already_running"))
    finally:
        await client.aclose()


def media(key: str, device: str, game: str) -> None:
    """Given a configured game and explicitly selected PC or TV,
    When the assistant launches that game through the installed media profile,
    Then the adapter accepts the launch and the operator sees the game on that display.
    Source: docs/guides/features.md#weather-research-and-games
    """
    asyncio.run(launch(device, game))
    require(
        input("Is the requested game visible on the selected display? [y/N] ")
        .strip()
        .lower()
        == "y"
    )


def physical_turn(key: str, device: str, game: str) -> None:
    """Given a Pi 3 B+ and a speaker within range of its default microphone,
    When the packaged benchmark replays its public wake and appointment stimulus,
    Then the voice turn must meet the physical benchmark's behavior checks.
    Source: docs/engineering/benchmarks.md#replay-and-physical-audio
    """
    model = Path("/proc/device-tree/model")
    if not model.is_file() or b"Raspberry Pi 3 Model B Plus" not in model.read_bytes():
        raise FileNotFoundError("Pi 3 B+ required")
    subprocess.run(
        ["make", "bench", "CASE=voice.turn", "PROFILE=pi3bplus", "AUDIO=physical"],
        cwd=ROOT,
        check=True,
    )


def speaker(key: str, device: str, game: str) -> None:
    """Given a selected PortAudio output and a listener,
    When a half-second tone is played at low amplitude,
    Then the listener confirms hearing it from the selected output.
    Source: docs/engineering/benchmarks.md#replay-and-physical-audio
    """
    import numpy as np
    import sounddevice as sd

    samples = np.arange(12000) / 24000
    sd.play(
        (0.05 * np.sin(2 * np.pi * 440 * samples)).astype("float32"),
        24000,
        device=int(device),
        blocking=True,
    )
    require(
        input("Did you hear the tone on the selected output? [y/N] ").strip().lower()
        == "y"
    )


def microphone(key: str, device: str, game: str) -> None:
    """Given speech near a selected PortAudio input or the Windows host's default input,
    When Xupon captures two seconds through the production input adapter,
    Then it receives a non-silent signal and releases the device.
    Source: docs/engineering/voice-interaction.md#from-wake-to-a-final-transcript
    """
    import numpy as np
    from xupon.adapters.audio.portaudio.microphone import SoundDeviceInput
    from xupon.adapters.audio.windows_host.client import AudioHost

    source = (
        AudioHost() if key == "audio.windows_host" else SoundDeviceInput(int(device))
    )
    deadline = time.monotonic() + 2
    audible = False
    try:
        while time.monotonic() < deadline:
            frames = source.read(0.1)
            if frames is not None and frames.size:
                # -60 dBFS distinguishes an audible test signal from near-zero idle frames.
                audible |= bool(np.max(np.abs(frames)) > 0.001)
        require(audible)
    finally:
        source.close()


@dataclass(frozen=True)
class HardwareTrial:
    """Describe an operator-selected trial without importing its device drivers."""

    run: Callable[[str, str, str], None]
    hint: str

    def evidence(self) -> tuple[str, str]:
        """Read the operator-observable contract from the function that enforces it."""
        return behavior(self.run.__doc__ or "", self.run.__name__)


HARDWARE = {
    "audio.microphone": HardwareTrial(
        microphone, "Speak near the PortAudio input (DEVICE=numeric input ID)."
    ),
    "audio.speaker": HardwareTrial(
        speaker, "Listen for a soft tone (DEVICE=numeric output ID)."
    ),
    "audio.windows_host": HardwareTrial(
        microphone, "Speak near the Windows default input (DEVICE=default)."
    ),
    "voice.pi": HardwareTrial(
        physical_turn, "Run the acoustic benchmark on the Pi itself (DEVICE=default)."
    ),
    "media.opencode": HardwareTrial(
        media,
        "Verify the game on the requested display (DEVICE=pc or tv, GAME=configured ID).",
    ),
}


def validate_device(key: str, device: str, game: str) -> None:
    """Reject incomplete selection before opening a device or a media session."""
    if key not in HARDWARE:
        raise ValueError("Select one hardware CASE from make test-live-list")
    if key in ("audio.microphone", "audio.speaker") and not device.isdecimal():
        raise ValueError("DEVICE must be the numeric PortAudio ID")
    if key in ("audio.windows_host", "voice.pi") and device != "default":
        raise ValueError("Explicitly select DEVICE=default")
    if key == "media.opencode" and (device not in ("pc", "tv") or not game):
        raise ValueError("Select DEVICE=pc or tv and GAME=<configured game ID>")


def hardware(key: str, device: str, game: str) -> Outcome:
    """Require a human witness for trials that depend on the actual sound or display."""
    validate_device(key, device, game)
    if key in ("audio.speaker", "media.opencode") and not sys.stdin.isatty():
        raise ValueError(
            "Run this case from an interactive terminal to confirm the result"
        )
    trial = HARDWARE[key]
    print(trial.hint, flush=True)
    try:
        trial.run(key, device, game)
        return Outcome.passed
    except Exception as error:
        return classify(error)
