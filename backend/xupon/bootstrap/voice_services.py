"""Tie lazy local voice startup to a voice worker's synchronous shutdown."""

from contextlib import ExitStack
from threading import Lock

from xupon.voice_interaction.speech_output.ports import Cancelled


class LocalVoiceService:
    """Serialize Piper startup and shutdown, including late batch requests."""

    def __init__(self, lifecycle: ExitStack) -> None:
        """Register cleanup before any synthesis thread can start the local server."""
        self.resources = ExitStack()
        self.lock = Lock()
        self.port: int | None = None
        self.closed = False
        lifecycle.callback(self.close)

    def prepare(self) -> int:
        """Reuse an initialized server and leave failed startup eligible for retry."""
        from xupon.adapters.tts.piper.server import piper_server

        with self.lock:
            if self.closed:
                raise Cancelled()
            if self.port is None:
                self.port = self.resources.enter_context(piper_server())
            return self.port

    def close(self) -> None:
        """Wait for ongoing initialization, then release the server exactly once."""
        with self.lock:
            self.closed = True
            self.resources.close()
