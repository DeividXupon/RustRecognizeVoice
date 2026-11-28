"""Render a terminal-cell snapshot and encode short recordings only when requested."""

import subprocess
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from typing import TypeAlias

import pyte
from pyte.graphics import FG_AIXTERM, FG_ANSI, FG_BG_256
from pyte.screens import Char

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont


Frame: TypeAlias = tuple[tuple[Char, ...], ...]
ANSI = {
    name: "#" + FG_BG_256[index - 30]
    for index, name in FG_ANSI.items()
    if index in range(30, 38)
}
ANSI.update(
    {name: "#" + FG_BG_256[index - 90 + 8] for index, name in FG_AIXTERM.items()}
)


def snapshot(screen: pyte.Screen) -> Frame:
    """Freeze character and color cells before the terminal paints the next frame."""
    return tuple(
        tuple(screen.buffer[y][x] for x in range(screen.columns))
        for y in range(screen.lines)
    )


@lru_cache
def font(bold: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Prefer a Unicode monospace font, with Pillow's bundled font as a fallback."""
    try:
        return ImageFont.truetype(
            "DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf", 14
        )
    except OSError:
        return ImageFont.load_default(size=14)


def color(name: str, default: str) -> str:
    """Resolve the ANSI, indexed and truecolor names emitted by pyte."""
    if name == "default":
        return default
    return ANSI.get(name, "#" + name)


def render(frame: Frame) -> Image.Image:
    """Draw contiguous foreground/background runs at their original grid positions."""
    image = Image.new("RGB", (len(frame[0]) * 10, len(frame) * 18), "#101418")
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(frame):
        left = 0
        for style, cells in groupby(row, key=lambda c: (c.fg, c.bg, c.reverse, c.bold)):
            chars = list(cells)
            fg, bg = color(style[0], "#e6edf3"), color(style[1], "#101418")
            if style[2]:
                fg, bg = bg, fg
            end = left + len(chars) * 10
            draw.rectangle((left, y * 18, end - 1, (y + 1) * 18 - 1), fill=bg)
            for offset, char in enumerate(chars):
                if char.data.strip():
                    draw.text(
                        (left + offset * 10, y * 18),
                        char.data,
                        font=font(style[3]),
                        fill=fg,
                    )
            left = end
    return image


def capture(directory: Path, last: Frame, history: list[Frame]) -> None:
    """Always save the last screen. Encode temporal cases as a bounded four-fps MP4."""
    screen = render(last)
    screen.save(directory / "screen.png")
    if history:
        command = [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{screen.width}x{screen.height}",
            "-r",
            "4",
            "-i",
            "-",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(directory / "screen.mp4"),
        ]
        with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
            assert encoder.stdin is not None
            with encoder.stdin as stream:
                for frame in [*history, last]:
                    stream.write(render(frame).tobytes())
            if encoder.wait(timeout=30):
                raise RuntimeError("Failed to encode the terminal recording")
