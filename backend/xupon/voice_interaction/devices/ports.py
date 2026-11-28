"""Sample formats and device lifecycle shared by capture backends."""

from collections.abc import Callable
from typing import Protocol, TypeAlias

import numpy as np
from numpy.typing import NDArray

FloatSamples: TypeAlias = NDArray[np.float32]
PCM16Samples: TypeAlias = NDArray[np.int16]
DeviceStatus: TypeAlias = Callable[[bool, str, str], None]


class InputSource(Protocol):
    """An open input device with its native rate in Hz and a display name."""

    name: str
    sample_rate: int

    def read(self, timeout: float) -> FloatSamples | None:
        """Return captured samples or None when the timeout in seconds elapses."""
        ...

    def close(self) -> None:
        """Release the stream so the device can be reopened after a disconnect."""
        ...
