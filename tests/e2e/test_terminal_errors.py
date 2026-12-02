"""Exercise error dialogs in both packaged terminal entry modes."""

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class TerminalErrors(TerminalJourney):
    """Drive the packaged keyboard and eyes views with synthetic provider failures."""

    def test_text_error_modal(self) -> None:
        """Given a keyboard request whose router receives HTTP 429,
        When the assistant reports the failure, then the modal shows the provider's
        reason and Escape returns to the composer.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """
        (self.root / "fixture-router-error").touch()
        with Terminal(
            [self.binary, "--python", str(self.voice_python())],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("Enter send")
            term.key(b"Hello")
            term.key(b"\r")
            term.shows("Error details")
            term.shows("shared tokens-per-minute limit", absent="private-fixture-value")
            term.shows("HTTP 429")
            term.key(b"\x1b")
            term.shows("Enter send", absent="Error details")
            term.key(b"\x1b")
            term.shows("/ to type")
            term.quit()

    def test_eyes_error_modal(self) -> None:
        """Given the streaming eyes view and a spoken request with a router failure,
        When the worker reports HTTP 429, then the same modal shows the reason
        and Enter dismisses it with the session still running.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """
        (self.root / "fixture-router-error").touch()
        with Terminal(
            [
                self.binary,
                "--python",
                str(self.voice_python()),
                "--eyes",
                "--pipeline",
                "streaming",
            ],
            self.env,
            self.artifacts,
        ) as term:
            term.key(b"\t")
            term.shows("FixtureSpeaker")
            term.key(b"\t")
            term.until(
                "eyes view visible",
                lambda: all("FixtureSpeaker" not in row for row in term.screen.display),
            )
            (self.root / "start-input").touch()
            term.shows("Error details")
            term.shows("shared tokens-per-minute limit", absent="private-fixture-value")
            term.shows("HTTP 429")
            term.key(b"\r")
            term.until(
                "error dialog dismissed",
                lambda: all("Error details" not in row for row in term.screen.display),
            )
            term.quit()

    def test_audio_startup_error_modal(self) -> None:
        """Given the eyes view started without its native audio executable,
        When the worker fails before listening, then a dismissible modal shows
        the actual audio host error.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """
        (self.root / ".runtime/audio-host/xupon-audio-host.exe").unlink()
        with Terminal(
            [
                self.binary,
                "--python",
                str(self.voice_python()),
                "--eyes",
                "--pipeline",
                "streaming",
            ],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("Error details")
            term.shows("Set up Windows audio")
            term.key(b"\r")
            term.shows("Set up Windows audio", absent="Error details")
            term.quit()
