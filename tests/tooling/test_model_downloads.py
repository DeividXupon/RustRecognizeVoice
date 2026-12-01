"""Verify setup recovers expired release links while enforcing pinned model digests."""

import hashlib
import io
import runpy
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from tests.support import CHECKOUT


class ModelDownloadTests(unittest.TestCase):
    """Exercise the same download entry point used by setup and CI."""

    def test_expired_release_link_refreshes_once_and_checks_the_model(self):
        """Given an expired GitHub release link for a missing shared model,
        When setup obtains a fresh redirect or the second request also fails,
        Then only a verified replacement is installed and the retry is bounded.

        Source: docs/guides/installation.md#choose-a-wake-word
        """
        model = "melspectrogram.onnx"
        data = b"synthetic public model"
        digest = hashlib.sha256(data).hexdigest()
        for status, replacement, expected in (
            (618, data, None),
            (618, b"damaged", RuntimeError),
            (618, 618, HTTPError),
            (404, None, HTTPError),
        ):
            with (
                self.subTest(status=status, replacement=replacement),
                tempfile.TemporaryDirectory() as folder,
            ):
                script = runpy.run_path(str(CHECKOUT / "scripts/download-models.py"))
                url = script["BASE"] + model
                hashes = script["HASHES"]
                for name in hashes:
                    hashes[name] = digest
                    if name != model:
                        (Path(folder) / name).write_bytes(data)
                responses = [HTTPError(url, status, "download failed", Message(), None)]
                if isinstance(replacement, int):
                    responses.append(
                        HTTPError(url, replacement, "still expired", Message(), None)
                    )
                elif isinstance(replacement, bytes):
                    responses.append(io.BytesIO(replacement))
                with (
                    patch("urllib.request.urlopen", side_effect=responses) as fetch,
                    patch("sys.argv", ["download-models.py", "--output", folder]),
                ):
                    if expected:
                        with self.assertRaises(expected):
                            script["main"]()
                        self.assertFalse((Path(folder) / model).exists())
                    else:
                        script["main"]()
                        self.assertEqual((Path(folder) / model).read_bytes(), data)
                self.assertFalse((Path(folder) / (model + ".part")).exists())
                self.assertEqual(fetch.call_args_list[0].args[0], url)
                self.assertEqual(fetch.call_count, len(responses))
                if status == 618:
                    refreshed = urlsplit(fetch.call_args.args[0])
                    self.assertTrue(refreshed.query)
                    self.assertEqual(refreshed._replace(query="").geturl(), url)
