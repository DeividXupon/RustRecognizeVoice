"""Exercise keyboard, packaged worker, storage and playback through real process boundaries."""

import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import CHECKOUT
from tests.support.terminal import household


class TerminalJourney(unittest.TestCase):
    """Use a different household for every journey, including failures and retries."""

    def setUp(self) -> None:
        """Set up synthetic native audio and explicit English/UTC regional settings."""
        directory = tempfile.TemporaryDirectory(prefix="xupon-e2e-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.env = household(self.root)
        self.env.update(
            XUPON_TIMEZONE="UTC", XUPON_UI_LANGUAGE="en", XUPON_HOLIDAY_REGION="US"
        )
        self.binary = str(Path(os.environ["XUPON_TEST_BINARY"]).resolve(strict=True))
        self.artifacts = Path(os.environ["XUPON_TEST_REPORT"]) / self._testMethodName

    def voice_python(self) -> Path:
        """Substitute synthetic providers only in the worker, preserving other packaged Python entry points."""
        launcher = self.root / "fixture-python"
        python = shlex.quote(sys.executable)
        script = shlex.quote(str(CHECKOUT / "tests/fixtures/terminal/voice_worker.py"))
        launcher.write_text(
            '#!/bin/sh\nif [ "$3" = xupon.bootstrap.worker ]; then\n'
            "if [ -f fail-next-start ]; then exit 1; fi\n"
            f'exec {python} {script} "$@"\nfi\nexec {python} "$@"\n'
        )
        launcher.chmod(0o755)
        return launcher
