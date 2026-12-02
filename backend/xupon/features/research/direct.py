"""Build bounded research evidence and try direct engines in configuration order."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from html import unescape
from typing import Protocol

from xupon.bootstrap.regional import message
from xupon.features.research.citations import public_url
from xupon.features.research.errors import ResearchError, ResearchNoEvidence

# Bound the writer's input and the source list shown in the terminal.
RESULT_LIMIT = 10
SEARCH_TIMEOUT_SECONDS = 10


class SearchEngine(Protocol):
    """Fetch public text results without owning a persistent research session."""

    name: str

    async def search(self, query: str) -> dict[str, object]:
        """Return text snippets and URLs or raise a display-safe research error."""
        ...


def _plain(value: object, limit: int) -> str:
    """Discard terminal control characters and clip untrusted source text."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        char if char.isprintable() else " " for char in unescape(value[:2048])
    )
    return " ".join(cleaned.split())[:limit]


def search_result(
    engine: str, rows: object, *, url_key: str, snippet_key: str
) -> dict[str, object]:
    """Keep distinct public citations paired with nonempty snippet evidence."""
    sources: list[dict[str, str]] = []
    excerpts: list[str] = []
    seen: set[str] = set()
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = public_url(row.get(url_key))
            title = _plain(row.get("title"), 180)
            snippet = _plain(row.get(snippet_key), 480)
            if not url or url in seen or not title or not snippet:
                continue
            seen.add(url)
            sources.append({"title": title, "url": url})
            excerpts.append(f"{title}\n{snippet}")
            if len(sources) == RESULT_LIMIT:
                break
    if not sources:
        raise ResearchNoEvidence(message("research.engine_no_sources", engine=engine))
    return {"engine": engine, "text": "\n\n".join(excerpts), "sources": sources}


async def paged_search(
    engine: str,
    fetch: Callable[[int], Awaitable[object]],
    *,
    url_key: str,
    snippet_key: str,
) -> dict[str, object]:
    """Fill the source list from at most two pages within ten seconds."""
    first = None
    keys = {"url_key": url_key, "snippet_key": snippet_key}
    try:
        async with asyncio.timeout(SEARCH_TIMEOUT_SECONDS):
            rows = await fetch(1)
            first = search_result(engine, rows, **keys)
            sources = first["sources"]
            if isinstance(sources, list) and len(sources) == RESULT_LIMIT:
                return first
            more = await fetch(2)
            if isinstance(rows, list) and isinstance(more, list):
                return search_result(engine, rows + more, **keys)
    except (ResearchError, TimeoutError) as error:
        if first is None:
            if isinstance(error, ResearchError):
                raise
            raise ResearchError(
                message("research.engine_unavailable", engine=engine)
            ) from error
    return first


class DirectResearch:
    """Use the first engine with useful evidence and keep requests independent."""

    def __init__(self, engines: Sequence[SearchEngine]) -> None:
        """Freeze the nonempty provider order owned by the installation."""
        if not engines:
            raise ValueError("At least one search engine is required")
        self.engines = tuple(engines)

    async def search(
        self, query: str, *, conversation_id: str | None = None
    ) -> dict[str, object]:
        """Fall back on expected failures only and let cancellation stop the chain."""
        failures: list[ResearchError] = []
        for engine in self.engines:
            try:
                return await engine.search(query)
            except ResearchError as error:
                failures.append(error)
        detail = " · ".join(map(str, failures))
        for failure in failures:
            if not isinstance(failure, ResearchNoEvidence):
                raise ResearchError(detail) from failure
        raise ResearchNoEvidence(detail)

    def close(self) -> None:
        """Complete worker shutdown. Each search owns its own transport."""

    async def aclose(self) -> None:
        """Complete async shutdown. Each search owns its own transport."""
