"""Run a bounded public text search using the synchronous DDGS library."""

import asyncio

from ddgs import DDGS
from ddgs.exceptions import DDGSException

from xupon.bootstrap.regional import message, regional
from xupon.features.research.direct import RESULT_LIMIT, paged_search
from xupon.features.research.errors import ResearchError
from xupon.storage.spans import measure


class DdgsSearch:
    """Collect search snippets without a browser session or model call."""

    name = "DDGS"

    @measure("ddgs", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Run blocking vendor I/O off the voice loop and return bounded evidence."""
        language, *subtags = regional().speech_language.lower().split("-")
        region = subtags[-1] if subtags and len(subtags[-1]) == 2 else ""
        locale = f"{region}-{language}" if region else "wt-wt"

        async def fetch(page: int) -> object:
            """Run one page off the voice loop and map vendor failures."""
            try:
                return await asyncio.to_thread(self._search, query, locale, page)
            except DDGSException as error:
                raise ResearchError(
                    message("research.engine_unavailable", engine=self.name)
                ) from error

        return await paged_search(self.name, fetch, url_key="href", snippet_key="body")

    @staticmethod
    def _search(query: str, region: str, page: int) -> object:
        """Give each vendor request five seconds and return the raw result for validation."""
        with DDGS(timeout=5) as client:
            return client.text(
                query,
                region=region,
                page=page,
                max_results=RESULT_LIMIT,
                backend="duckduckgo,yahoo,mojeek",
            )
