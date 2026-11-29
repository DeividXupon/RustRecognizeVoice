"""Verify direct search providers with a public query and no model account."""

import os

from livekit.catalog import Probe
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


async def searxng(case: Probe) -> None:
    """Given a SearXNG instance with JSON search enabled and a public query,
    When the adapter calls the configured instance,
    Then it returns relevant text with a public source.
    Source: docs/guides/providers.md#direct-search
    """
    from xupon.adapters.research.searxng.client import SearxngSearch

    _check(
        await SearxngSearch(os.environ["XUPON_LIVE_SEARXNG_URL"]).search(QUERY),
        "SearXNG",
    )
