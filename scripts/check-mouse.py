#!/usr/bin/env python3
"""Display mouse events received by the current terminal or SSH session."""
import os
import re
import select
import sys
import termios
import time
import tty
from pathlib import Path


def main() -> None:
    """Display mouse actions in a terminal session and restore input modes on exit."""
    if not sys.stdin.isatty():
        raise SystemExit("Run this test in the terminal where mouse clicks fail.")
    pattern = re.compile(rb"\x1b\[<(\d+);(\d+);(\d+)([Mm])|\x1b\[M([\s\S]{3})")
    names = {0: "LEFT", 1: "MIDDLE", 2: "RIGHT", 3: "RELEASED"}
    counts = dict.fromkeys(("LEFT", "MIDDLE", "RIGHT"), 0)
    path = Path(__file__).resolve().parent.parent / "logs" / "mouse-check.log"
    path.parent.mkdir(exist_ok=True)
    original = termios.tcgetattr(sys.stdin)
    pending = b""
    with path.open("w") as log:
        def report(message: str) -> None:
            """Redraw the diagnostic message inside the current terminal session."""
            print(message, end="\r\n", flush=True)
            log.write(message + "\n")
            log.flush()

        report("Click LEFT, RIGHT and MIDDLE inside this terminal. Q quits (45 s limit).")
        report("Only clicks are logged. Audio and typed text are excluded.")
        try:
            tty.setraw(sys.stdin)
            # Enable the mouse modes requested by Crossterm in the dashboard.
            print("\x1b[?1000h\x1b[?1002h\x1b[?1003h\x1b[?1015h\x1b[?1006h", end="", flush=True)
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if not select.select([sys.stdin], [], [], 0.1)[0]:
                    continue
                data = os.read(sys.stdin.fileno(), 4096)
                if not data:
                    break
                pending += data
                while (match := pattern.search(pending)) is not None:
                    if match[5] is not None:
                        code, x, y = (value - 32 for value in match[5])
                        released = (code & 3) == 3
                    else:
                        code, x, y = map(int, match.group(1, 2, 3))
                        released = match[4] == b"m"
                    if not (code & (32 | 64 | 128)):
                        name = names[code & 3]
                        report(f'{name}: {"released" if released else "pressed"} ({x}, {y})')
                        if not released and name in counts:
                            counts[name] += 1
                    pending = pending[match.end():]
                if b"q" in pending.lower() or b"\x03" in pending:
                    break
                pending = pending[-128:]
        finally:
            print("\x1b[?1006l\x1b[?1015l\x1b[?1003l\x1b[?1002l\x1b[?1000l", end="", flush=True)
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original)
        report("Received: " + ", ".join(f"{name}={count}" for name, count in counts.items()))
        if not counts["MIDDLE"]:
            report("No middle click reached the program during this session.")
        report(f"Result saved in {path}")


if __name__ == "__main__":
    main()
