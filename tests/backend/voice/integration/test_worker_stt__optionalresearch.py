"""Exercise optional research setup in an isolated worker installation."""

import asyncio
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import xupon.bootstrap.worker as worker
from xupon.features.research.direct import DirectResearch
from xupon.features.research.errors import ResearchError


class OptionalResearchTests(unittest.TestCase):
    """Check accepted profiles and suppress private details from invalid ones."""

    def setUp(self) -> None:
        """Use an isolated installation without the contributor's research settings."""
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.config = Path("config/research.json")
        self.config.parent.mkdir()

    def test_enabled_research_defaults_to_direct_engines(self) -> None:
        """Given an enabled research profile with no explicit engine list,
        When the worker starts,
        Then it uses DDGS followed by SearXNG.

        Source: docs/guides/providers.md#direct-search
        """
        self.config.write_text('{"enabled":true}')
        research = worker.start_research()
        self.assertIsInstance(research, DirectResearch)
        self.assertEqual(
            [engine.name for engine in research.engines], ["DDGS", "SearXNG"]
        )

    def test_explicit_research_engine_order_is_respected(self) -> None:
        """Given an enabled research profile with a custom order,
        When the worker starts,
        Then it searches in the specified order.

        Source: docs/guides/providers.md#direct-search
        """
        self.config.write_text('{"enabled":true,"engines":["searxng","ddgs"]}')
        research = worker.start_research()
        self.assertIsInstance(research, DirectResearch)
        self.assertEqual(
            [engine.name for engine in research.engines], ["SearXNG", "DDGS"]
        )

    def test_invalid_research_configuration_does_not_abort_voice_application(
        self,
    ) -> None:
        """Given an optional research integration,
        When the configured research service is invalid,
        Then the voice application stays running and the error omits private details.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_worker_stt.py#L323-L331
        """
        self.config.write_text(
            '{"enabled":true,"engines":["private configuration detail"]}'
        )
        research = worker.start_research()
        self.assertIsNotNone(research)
        with self.assertRaises(ResearchError) as failure:
            asyncio.run(research.search("Consulta pública"))
        self.assertNotIn("private configuration detail", str(failure.exception))
        self.assertTrue(str(failure.exception))
        research.close()

    def test_missing_or_disabled_profile_keeps_research_off(self) -> None:
        """Given a missing or disabled research profile,
        When the worker starts,
        Then it skips the search service.

        Source: docs/guides/providers.md#optional-web-research
        """
        self.assertIsNone(worker.start_research())
        self.config.write_text('{"enabled":false,"engines":["searxng"]}')
        self.assertIsNone(worker.start_research())
