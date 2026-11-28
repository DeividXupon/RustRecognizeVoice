"""Exercise speech provider selection in both worker modes using synthetic inputs."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xupon.bootstrap.worker as worker


class OptionalResearchTests(unittest.TestCase):
    def test_invalid_research_configuration_does_not_abort_voice_application(
        self,
    ) -> None:
        """Given an optional research integration,
        When the configured research service is invalid,
        Then the voice application stays running.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L323-L331
        """
        with patch(
            "xupon.adapters.research.opencode.client.OpenCodeResearch",
            side_effect=RuntimeError("private configuration detail"),
        ):
            research = worker.start_research()
        self.assertIsNotNone(research)
        with self.assertRaises(Exception) as failure:
            asyncio.run(research.search("Consulta pública"))
        self.assertNotIn("private configuration detail", str(failure.exception))
        self.assertTrue(str(failure.exception))
        research.close()

    def test_partially_started_research_is_closed_after_start_failure(self) -> None:
        """Given an optional research integration,
        When research starts partially and then fails,
        Then the acquired service is closed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L333-L341
        """
        backend = Mock(enabled=True)
        backend.start.side_effect = RuntimeError("private backend detail")
        with patch(
            "xupon.adapters.research.opencode.client.OpenCodeResearch",
            return_value=backend,
        ):
            unavailable = worker.start_research()
        backend.close.assert_called_once_with()
        with self.assertRaises(Exception) as result:
            asyncio.run(unavailable.search("example"))
        self.assertNotIn("private backend detail", str(result.exception))

    def test_explicitly_disabled_research_does_not_start_server(self) -> None:
        """Given an optional research integration,
        When research is disabled,
        Then no server is started.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L343-L347
        """
        backend = SimpleNamespace(enabled=False, start=Mock(), close=Mock())
        with patch(
            "xupon.adapters.research.opencode.client.OpenCodeResearch",
            return_value=backend,
        ):
            self.assertIsNone(worker.start_research())
        backend.start.assert_not_called()
