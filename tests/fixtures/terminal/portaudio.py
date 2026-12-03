"""Silent synthetic input for packaged PortAudio startup checks."""

import time
from collections.abc import Callable
from types import SimpleNamespace

import numpy as np
from numpy.typing import NDArray

default = SimpleNamespace(device=(1, 2))
devices: list[dict[str, str | int]] = [
    {"name": "SecondaryMic", "max_input_channels": 1, "default_samplerate": 16000},
    {"name": "FixtureMic", "max_input_channels": 1, "default_samplerate": 16000},
    {"name": "FixtureOutput", "max_input_channels": 0, "default_samplerate": 48000},
]


def query_devices(
    device: int | None = None, kind: str | None = None
) -> dict[str, str | int] | list[dict[str, str | int]]:
    """Mirror device enumeration and single-device lookups for the fixture microphone."""
    if device is not None:
        return devices[device]
    return devices[1 if kind == "input" else 2] if kind else devices


def check_input_settings(**settings: object) -> None:
    """Accept the mono, float32 capture settings supplied by the packaged worker."""


class InputStream:
    """Deliver silent 20 ms frames while the worker polls the input stream."""

    def __init__(
        self,
        *,
        callback: Callable[[NDArray[np.float32], int, object, object], None],
        **options: object,
    ) -> None:
        """Keep the callback owned by this stream until capture stops."""
        self.running = False
        self.callback = callback

    @property
    def active(self) -> bool:
        """Feed one quiet frame whenever the worker checks a started stream."""
        if self.running:
            time.sleep(0.01)
            self.callback(np.zeros((320, 1), dtype=np.float32), 320, None, None)
        return self.running

    def start(self) -> None:
        """Allow subsequent polls to deliver frames."""
        self.running = True

    def abort(self) -> None:
        """Stop producing frames immediately."""
        self.running = False

    def close(self) -> None:
        """Release the synthetic capture stream."""
        self.running = False
