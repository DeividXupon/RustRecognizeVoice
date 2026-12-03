"""Verify that the distributed application can start in an empty working tree."""

import os
import subprocess
import sys
import unittest

from tests.support import CHECKOUT


class PackagingTests(unittest.TestCase):
    """Check packaged resources and process cleanup across all public launch modes."""

    def test_packaged_startup(self) -> None:
        """Given a built terminal and a disposable installation with synthetic devices,
        When streaming, an explicit input, automatic audio and the bilingual demo launch,
        Then system audio lists and opens the default device without a WASAPI host
        and shutdown removes each extracted worker.

        Source: docs/engineering/frontend-worker.md#native-host-and-distribution
        """
        subprocess.run(
            [
                sys.executable,
                str(CHECKOUT / "tests/package_smoke.py"),
                os.environ["XUPON_TEST_BINARY"],
            ],
            check=True,
            timeout=150,
        )
