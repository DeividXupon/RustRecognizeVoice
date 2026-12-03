"""Resolve PortAudio's default input and enumerate named system devices."""

from typing import Literal


def default_device(direction: Literal["input", "output"]) -> int | None:
    """Read the current system default index, with None indicating no configured endpoint."""
    import sounddevice as sd

    index = int(sd.default.device[0 if direction == "input" else 1])
    return index if index >= 0 else None


def system_devices() -> tuple[list[tuple[int, str]], int | None, str | None]:
    """Return named inputs, the default input index and the default output name without opening streams."""
    import sounddevice as sd

    default_input = default_device("input")
    output = default_device("output")
    inputs = [
        (index, str(device["name"]))
        for index, device in enumerate(sd.query_devices())
        if device["max_input_channels"] > 0
    ]
    return (
        inputs,
        default_input,
        str(sd.query_devices(output, "output")["name"]) if output is not None else None,
    )
