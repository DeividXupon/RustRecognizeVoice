"""Protocol compatibility and backend-owned activation without a terminal or hardware."""

from tests.support import CHECKOUT
from contextlib import redirect_stdout
from io import StringIO
import json
from queue import Queue
from unittest import TestCase
from xupon.bootstrap.protocol import decode_command, emit, read_commands


class WireContractTests(TestCase):
    def test_text_command_requires_a_bounded_nonempty_line(self) -> None:
        """Given a message from the terminal composer,
        When the worker decodes its JSON payload,
        Then it accepts UTF-8 text within the limit and rejects blank lines and controls.

        Source: docs/engineering/frontend-worker.md#terminal-and-worker
        """

        def decode(text: str) -> object:
            """Send the given text through the JSON decoder."""
            return decode_command(json.dumps({"command": "submit_text", "text": text}))

        self.assertEqual(
            decode("é" * 2048), {"command": "submit_text", "text": "é" * 2048}
        )
        for invalid in ("  ", "é" * 2049, "a\nb", "a\x1bb"):
            with self.assertRaises(ValueError):
                decode(invalid)

    def test_terminal_commands(self) -> None:
        """Given the shared terminal command fixtures,
        When messages are decoded by the worker,
        Then valid commands retain their fields and invalid commands are rejected.

        Source: contracts/terminal-worker.json
        """
        fixture = CHECKOUT / "contracts/terminal-worker.json"
        data = json.loads(fixture.read_text())
        for message in data["valid_commands"]:
            self.assertEqual(decode_command(json.dumps(message)), message)
        for bad in data["invalid_commands"]:
            with self.subTest(message=bad), self.assertRaises(ValueError):
                decode_command(json.dumps(bad))

    def test_terminal_diagnostic_events(self) -> None:
        """Given recoverable and fatal diagnostics sent to the terminal,
        When the worker emits the shared diagnostic, wake and reply fixtures,
        Then messages, turn associations and audio time survive JSON Lines encoding.

        Source: contracts/terminal-worker.json
        """
        fixture = CHECKOUT / "contracts/terminal-worker.json"
        data = json.loads(fixture.read_text())
        for expected in (
            *data["diagnostic_events"],
            *data["wake_events"],
            *data["reply_events"],
        ):
            fields = {key: value for key, value in expected.items() if key != "event"}
            output = StringIO()
            with redirect_stdout(output):
                emit(expected["event"], **fields)
            self.assertEqual(json.loads(output.getvalue()), expected)

    def test_reader_routes_panel_requests_and_ends_on_eof(self) -> None:
        """Given an input stream shared by the panel and worker control queues,
        When stdin carries a panel request, a control and then EOF,
        Then the requests reach their respective owners and EOF requests shutdown.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_wake_policy.py#L29-L36
        """
        route = [
            {"command": "calendar_view", "request": 6, "date": "2026-04-01"},
            {"command": "adjust_threshold", "increase": True},
        ]
        commands, panel = Queue(), []
        read_commands(
            StringIO("\n".join(map(json.dumps, route))),
            commands,
            panel.append,
            panel.append,
        )
        self.assertEqual(panel, route[:1])
        self.assertEqual(commands.get_nowait(), route[1])
        self.assertEqual(commands.get_nowait(), {"command": "shutdown"})
