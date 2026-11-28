"""Interrupt a streaming voice turn through the packaged terminal and its audio host."""

import json
import shlex
import sys

from tests.support import CHECKOUT
from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class VoiceJourney(TerminalJourney):
    """Check the user-visible voice workflow in the packaged application."""

    def test_voice_interruption(self) -> None:
        """Given a spoken reply whose writer still has text to produce,
        When the user presses Space after the device receives reply audio,
        Then the device cancels that output and the final text appears without starting audio again.

        Source: docs/engineering/voice-interaction.md#response-interruption-and-memory
        """
        launcher = self.root / "fixture-python"
        script = CHECKOUT / "tests/fixtures/terminal/voice_worker.py"
        launcher.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "$@"\n'
        )
        launcher.chmod(0o755)

        def device_events() -> list[dict[str, object]]:
            """Read completed JSON Lines written by the synthetic physical output."""
            log = self.root / "device.jsonl"
            if not log.is_file():
                return []
            return [json.loads(line) for line in log.read_text().split("\n")[:-1]]

        with Terminal(
            [self.binary, "--python", str(launcher)],
            self.env,
            self.artifacts,
            video=True,
        ) as term:
            term.shows("FixtureSpeaker")
            (self.root / "start-input").touch()
            term.shows("The first phrase")
            term.until(
                "device playing reply PCM",
                lambda: any(e["event"] == "audio" for e in device_events()),
            )
            output = next(e["id"] for e in device_events() if e["event"] == "audio")
            term.key(b" ")
            term.until(
                "device cancelled the same output",
                lambda: {"event": "cancel", "id": output} in device_events(),
            )
            (self.root / "release-writer").touch()
            term.shows("The final sentence arrived.")
            term.quit()
            self.assertEqual(
                [e["id"] for e in device_events() if e["event"] == "audio"], [output]
            )
