"""Send and review typed and spoken messages across the packaged terminal and worker."""

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class TextJourney(TerminalJourney):
    """Exercise the composer and history with synthetic providers in both modes."""

    def test_text_conversation(self) -> None:
        """Given the default terminal session with the message field focused,
        When the user edits, sends, reviews, and starts another session from the composer,
        Then earlier turns are reachable until reset, the next reply has fresh context,
        and no audio device is started.

        Source: docs/reference/controls.md#dashboard-and-panels
        """
        with Terminal(
            [self.binary, "--python", str(self.voice_python())],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("Enter send")
            term.key("Qual é a cor?x".encode())
            term.key(b"\x7f")
            term.key(b"\r")
            term.shows("Fixture reply (0 prior messages): Qual é a cor?")
            term.key(b"\x1b[200~Why?\nExplain.\x1b[201~")
            term.key(b"\r")
            term.shows("Fixture reply (2 prior messages): Why? Explain.")
            term.key(b"\x1b[200~" + b"Long message. " * 150 + b"\x1b[201~")
            term.key(b"\r")
            term.shows("Fixture reply (4 prior messages): Long message.")
            term.key(b"\x1b")
            term.shows("/ to type")
            term.key(b"\x1b[H")
            term.shows("Fixture reply (0 prior messages): Qual é a cor?")
            term.shows("Fixture reply (2 prior messages): Why? Explain.")
            term.key(b"/")
            term.shows("Enter send")
            term.key(b"\x0e")
            term.shows("New conversation started.", absent="Why? Explain.")
            term.key(b"A new topic.\r")
            term.shows("Fixture reply (0 prior messages): A new topic.")
            term.key(b"\x1b")
            term.shows("/ to type")
            term.quit()
        self.assertFalse((self.root / "device.jsonl").exists())

    def test_voice_and_keyboard_history(self) -> None:
        """Given the voice dashboard with synthetic audio devices and providers,
        When the user speaks, types, scrolls and clicks New session,
        Then both exchanges share the original context and the button starts a fresh one.

        Source: docs/reference/controls.md#dashboard-and-panels
        """
        with Terminal(
            [
                self.binary,
                "--audio",
                "--pipeline",
                "streaming",
                "--python",
                str(self.voice_python()),
            ],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("FixtureSpeaker")
            (self.root / "start-input").touch()
            (self.root / "release-writer").touch()
            term.shows("The final sentence arrived.")
            term.key(b"/")
            term.shows("Enter send")
            term.key(
                b"\x1b[200~Typed from the dashboard. "
                + b"More context. " * 160
                + b"Last typed words.\x1b[201~"
            )
            term.key(b"\r")
            term.shows(
                "Fixture typed reply (2 prior messages): Typed from the dashboard."
            )
            term.key(b"\x1b[<64;10;20M" * 40)
            term.shows("Can you describe the sound?", absent="Fixture typed reply")
            term.shows("The final sentence arrived.")
            term.key(b"\x1b")
            term.shows("/ to type")
            term.key(b"\x1b[F")
            term.shows("Last typed words.", absent="Can you describe the sound?")
            term.shows("New session")
            row, column = next(
                (row, line.index("New session") + 1)
                for row, line in enumerate(term.screen.display, start=1)
                if "New session" in line
            )
            term.key(f"\x1b[<0;{column};{row}M".encode())
            term.shows("New conversation started.", absent="Last typed words.")
            term.key(b"/")
            term.shows("Enter send")
            term.key(b"Start fresh.\r")
            term.shows("Fixture typed reply (0 prior messages): Start fresh.")
            term.key(b"\x1b")
            term.shows("/ to type")
            term.quit()
