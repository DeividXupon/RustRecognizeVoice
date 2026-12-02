"""Send and receive typed messages across the packaged terminal and worker."""

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class TextJourney(TerminalJourney):
    """Exercise the composer and the text-only provider path with a synthetic writer."""

    def test_text_conversation(self) -> None:
        """Given the default terminal session with the message field focused,
        When the user edits and sends two messages,
        Then the replies retain history and no audio device is started.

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
            term.key(b"\x1b")
            term.shows("/ to type")
            term.quit()
        self.assertFalse((self.root / "device.jsonl").exists())
