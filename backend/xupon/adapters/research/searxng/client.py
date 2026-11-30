"""Call a configured SearXNG JSON endpoint with a public search query."""

from urllib.parse import urlsplit

import httpx

from xupon.bootstrap.regional import message, regional
from xupon.features.research.direct import paged_search
from xupon.features.research.errors import ResearchError
from xupon.features.research.settings import LEGACY_SEARXNG_URL as DEFAULT_URL
from xupon.storage.provider_details import ProviderFailure, response_body
from xupon.storage.spans import measure


class SearxngSearch:
    """Use the instance's configured engines and close HTTP resources after each request."""

    name = "SearXNG"

    def __init__(
        self,
        url: object = DEFAULT_URL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Validate the base URL and allow an isolated transport for contract tests."""
        if (
            not isinstance(url, str)
            or not url
            or any(c.isspace() or ord(c) < 32 for c in url)
        ):
            raise ValueError("Invalid SearXNG base URL")
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.port == 0
        ):
            raise ValueError("Invalid SearXNG base URL")
        self.url = url.rstrip("/") + "/search"
        self.transport = transport

    @measure("searxng", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Read JSON with a ten-second overall deadline, including response transfer."""
        language = regional().speech_language
        async with httpx.AsyncClient(
            transport=self.transport, trust_env=False
        ) as client:

            async def fetch(page: int) -> object:
                """Read one page from the configured JSON search endpoint."""
                try:
                    response = await client.get(
                        self.url,
                        params={
                            "q": query,
                            "format": "json",
                            "language": language,
                            "pageno": page,
                        },
                    )
                    response.raise_for_status()
                    data: object = response.json()
                    if isinstance(data, dict) and data.get("error"):
                        raise ResearchError(
                            message("research.engine_unavailable", engine=self.name)
                        ) from ProviderFailure(
                            {
                                "reason": "provider_error",
                                **response_body(response, response.content),
                            }
                        )
                except (httpx.HTTPError, ValueError) as error:
                    raise ResearchError(
                        message("research.engine_unavailable", engine=self.name)
                    ) from error
                return data.get("results") if isinstance(data, dict) else None

            return await paged_search(
                self.name, fetch, url_key="url", snippet_key="content"
            )
