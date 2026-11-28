#!/usr/bin/env python3
"""Play the public stimulus on the collector's physical output during acoustic checks."""

from benchkit.catalog import ASSETS
from benchkit.signals import mark


def main() -> None:
    """Timestamp software submission and drain. Room propagation requires separate instrumentation."""
    import sounddevice as sd

    audio = (
        (ASSETS / "wake.s16le").read_bytes()
        + bytes(16000)
        + (ASSETS / "command.s16le").read_bytes()
    )
    with sd.RawOutputStream(samplerate=16000, channels=1, dtype="int16") as speaker:
        mark("stimulus")
        speaker.write(audio)
    mark("speech_end")


if __name__ == "__main__":
    main()
