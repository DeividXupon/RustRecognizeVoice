"""Exercise keyboard, packaged worker, storage and playback through real process boundaries."""

import os
import tempfile
import unittest
from pathlib import Path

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
