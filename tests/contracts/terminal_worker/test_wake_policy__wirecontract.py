"""Protocol compatibility and backend-owned activation without a terminal or hardware."""

from tests.support import CHECKOUT
from io import StringIO
import json
from queue import Queue
from unittest import TestCase
from xupon.bootstrap.protocol import decode_command, read_commands


class WireContractTests(TestCase):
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
