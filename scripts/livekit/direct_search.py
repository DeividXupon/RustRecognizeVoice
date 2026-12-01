"""Verify direct search providers with a public query and no model account."""

import os

from livekit.catalog import ROOT, Probe
from livekit.checks import require

QUERY = "Python programming language documentation"


def _check(result: dict[str, object], engine: str) -> None:
    """Require evidence and at least one cited public source from the selected engine."""
    sources = result.get("sources")
    text = result.get("text")
    require(
        result.get("engine") == engine
        and isinstance(text, str)
        and "python" in text.casefold()
        and isinstance(sources, list)
        and any(
            isinstance(source, dict)
            and str(source.get("url", "")).startswith(("https://", "http://"))
            for source in sources
        )
    )


async def ddgs(case: Probe) -> None:
    """Given a public query for Python documentation,
    When the DDGS adapter searches through its configured backend,
    Then it returns relevant text with a public source.
    Source: docs/guides/providers.md#direct-search
    """
    from xupon.adapters.research.ddgs.client import DdgsSearch

    _check(await DdgsSearch().search(QUERY), "DDGS")


async def exa(case: Probe) -> None:
    """Given an exported Exa API key and a public Python documentation query,
    When the production adapter performs one Lite search,
    Then it returns relevant highlights and a public citation.
    Source: docs/guides/providers.md#exa
    """
    from xupon.adapters.research.exa.client import ExaSearch

    _check(await ExaSearch().search(QUERY), "Exa")


async def claude(case: Probe) -> None:
    """Given a public Python documentation query and an Anthropic key,
    When Claude uses its hosted web search,
    Then the evidence contains relevant text and a cited public source.
    Source: docs/guides/providers.md#claude
    """
    from xupon.adapters.research.claude.client import ClaudeWebSearch

    _check(await ClaudeWebSearch().search(QUERY), "Claude")


async def openai(case: Probe) -> None:
    """Given an authenticated OpenAI web search and a public documentation query,
    When the search tool answers,
    Then its evidence contains relevant text and a public citation.
    Source: docs/guides/providers.md#openai
    """
    from xupon.adapters.research.openai.client import OpenAIWebSearch

    _check(await OpenAIWebSearch().search(QUERY), "OpenAI")


async def searxng(case: Probe) -> None:
    """Given the project SearXNG dependency or an optional external endpoint,
    When the adapter performs a public query for Python documentation,
    Then it returns relevant text with a public source.
    Source: docs/guides/providers.md#direct-search
    """
    from xupon.adapters.research.searxng.client import SearxngSearch
    from xupon.adapters.research.searxng.managed import ManagedSearxngSearch

    url = os.getenv("XUPON_LIVE_SEARXNG_URL")
    engine = SearxngSearch(url) if url else ManagedSearxngSearch(ROOT)
    _check(await engine.search(QUERY), "SearXNG")
