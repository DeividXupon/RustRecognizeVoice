"""Drive a packaged application under a real PTY and retain the last visible state on failure."""

import errno
import fcntl
import json
import os
import pty
import select
import shutil
import signal
import struct
import subprocess
import termios
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from types import TracebackType

import pyte

from tests.support import CHECKOUT
from tests.support.screen_capture import Frame, snapshot


def household(root: Path) -> dict[str, str]:
    """Prepare only public settings and synthetic audio devices in an empty installation."""
    (root / "config").mkdir()
    shutil.copy(CHECKOUT / "config/pipeline.json", root / "config")
    fixtures = CHECKOUT / "tests/fixtures/terminal"
    shutil.copy(fixtures / "portaudio.py", root / "sounddevice.py")
    host = root / ".runtime/audio-host/xupon-audio-host.exe"
    host.parent.mkdir(parents=True)
    shutil.copy(fixtures / "host.py", host)
    host.chmod(0o755)
    env = {
        key: os.environ[key]
        for key in ("PATH", "LD_LIBRARY_PATH", "LC_ALL", "LANG")
        if key in os.environ
    }
    env.update(XUPON_ROOT=str(root), HOME=str(root), TERM="xterm-256color")
    return env


class Terminal:
    """Bound all waits and isolate the entire terminal, worker and device process group."""

    def __init__(
        self,
        argv: list[str],
        env: dict[str, str],
        artifacts: Path,
        *,
        video: bool = False,
    ) -> None:
        """Start the child in its disposable household at a fixed, reproducible screen size."""
        self.artifacts = artifacts
        self.root = Path(env["XUPON_ROOT"])
        self.screen = pyte.Screen(120, 32)
        self.stream = pyte.ByteStream(self.screen)
        self.started = time.monotonic()
        self.video = video
        self.frames: deque[tuple[float, Frame]] = deque(maxlen=60)
        self.trace: list[dict[str, object]] = []
        self.status: int | None = None
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
                os.chdir(self.root)
                os.execve(argv[0], argv, env)
            finally:
                os._exit(127)

    def __enter__(self) -> "Terminal":
        """Return the interactive handle for the lifetime of a scenario."""
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Persist failure evidence before household cleanup and reap any surviving processes."""
        try:
            if error is not None:
                try:
                    self.save_failure(error)
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                    subprocess.SubprocessError,
                ) as diagnostic:
                    error.add_note(
                        f"Additional terminal evidence unavailable: {diagnostic}"
                    )
        finally:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if self.status is None:
                os.waitpid(self.pid, 0)
            os.close(self.fd)

    def record(self, event: str) -> None:
        """Record a scenario milestone using seconds since the terminal opened."""
        self.trace.append(
            {"seconds": round(time.monotonic() - self.started, 3), "event": event}
        )

    def key(self, key: bytes) -> None:
        """Deliver one terminal key sequence and timestamp it for replay."""
        self.record(f"key {key!r}")
        os.write(self.fd, key)

    def pump(self) -> None:
        """Drain the PTY, parse terminal escapes and sample temporal scenarios at four frames/s."""
        if select.select([self.fd], [], [], 0.04)[0]:
            try:
                data = os.read(self.fd, 65536)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                data = b""
            self.stream.feed(data)
        now = time.monotonic() - self.started
        if self.video and (not self.frames or now - self.frames[-1][0] >= 0.25):
            self.frames.append((now, snapshot(self.screen)))
        if self.status is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = os.waitstatus_to_exitcode(status)

    def until(
        self, reason: str, predicate: Callable[[], bool], timeout: float = 15
    ) -> None:
        """Wait for observable evidence while draining output and detecting premature exit."""
        self.record(f"waiting for {reason}")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump()
            if predicate():
                self.record(f"observed {reason}")
                return
            if self.status is not None:
                break
        raise AssertionError(
            f"Expected {reason}; exit={self.status}. Evidence: {self.artifacts}"
        )

    def shows(self, text: str, *, absent: str = "") -> None:
        """Require visible text and optionally the disappearance of the previous page's content."""

        def matches() -> bool:
            """Compare rendered cells after terminal escape sequences have been interpreted."""
            visible = "\n".join(self.screen.display).casefold()
            return text.casefold() in visible and (
                not absent or absent.casefold() not in visible
            )

        self.until(
            f"screen containing {text!r}" + (f" without {absent!r}" if absent else ""),
            matches,
        )

    def quit(self) -> None:
        """Request normal shutdown and require a zero exit code."""
        self.key(b"q")
        self.until("clean process exit", lambda: self.status == 0)

    def save_failure(self, error: BaseException) -> None:
        """Save synthetic terminal and device evidence without copying household configuration."""
        from tests.support.screen_capture import capture

        self.artifacts.mkdir(parents=True, exist_ok=True)
        self.record(str(error))
        (self.artifacts / "events.json").write_text(json.dumps(self.trace, indent=2))
        for source in (
            "logs/worker.log",
            "device.jsonl",
            "logs/pipeline-metrics.jsonl",
        ):
            path = self.root / source
            if path.is_file():
                shutil.copy(path, self.artifacts / path.name)
        lines = list(self.screen.display)
        (self.artifacts / "screen.txt").write_text("\n".join(lines), encoding="utf-8")
        capture(
            self.artifacts, snapshot(self.screen), [frame for _, frame in self.frames]
        )
