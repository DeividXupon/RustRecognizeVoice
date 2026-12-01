"""Retrieve ranked public excerpts in the configured Exa search mode."""

import asyncio

import httpx

from xupon.adapters.auth._bearer.credentials import api_key
from xupon.bootstrap.regional import message, regional
from xupon.features.research.direct import (
    RESULT_LIMIT,
    SEARCH_TIMEOUT_SECONDS,
    search_result,
)
from xupon.features.research.errors import ResearchError
from xupon.features.research.settings import DEFAULT_EXA_MODEL, EXA_MODELS
from xupon.storage import configuration
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    response_body,
)
from xupon.storage.spans import measure

# Allow headroom beyond Exa's typical 15s Deep and 40s Deep Reasoning latency.
_DEEP_TIMEOUT_SECONDS = {"deep": 25, "deep-reasoning": 60}


class ExaSearch:
    """Query Exa on demand so a missing key only affects its own cascade attempt."""

    name = "Exa"

    def __init__(
        self,
        model: object = DEFAULT_EXA_MODEL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Validate the installation's selected search mode before opening a connection."""
        if not isinstance(model, str) or model not in EXA_MODELS:
            raise ValueError("Invalid Exa search mode")
        self.model = model
        self._transport = transport

    @measure("exa", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Request up to ten results within the selected mode's deadline."""
        key = api_key("exa", configuration.EXA_API_KEY_FILE)
        if not key:
            raise ResearchError(
                message("research.exa_key_required")
            ) from ProviderFailure({"reason": "missing_key"})
        payload: dict[str, object] = {
            "query": query,
            "type": self.model,
            "numResults": RESULT_LIMIT,
            "contents": {"highlights": True},
        }
        if country := regional().speech_country:
            payload["userLocation"] = country
        unavailable = message("research.engine_unavailable", engine=self.name)
        deadline = _DEEP_TIMEOUT_SECONDS.get(self.model, SEARCH_TIMEOUT_SECONDS)
        try:
            async with (
                asyncio.timeout(deadline),
                httpx.AsyncClient(
                    transport=self._transport,
                    trust_env=False,
                    timeout=httpx.Timeout(5.0, read=deadline),
                ) as client,
                client.stream(
                    "POST",
                    "https://api.exa.ai/search",
                    headers={"x-api-key": key},
                    json=payload,
                ) as response,
            ):
                if not response.is_success:
                    raise ResearchError(unavailable) from ProviderFailure(
                        {"reason": "http_error", **await read_error_response(response)}
                    )
                await response.aread()
                return self._evidence(response)
        except (httpx.HTTPError, TimeoutError) as error:
            raise ResearchError(unavailable) from error

    def _evidence(self, response: httpx.Response) -> dict[str, object]:
        """Normalize Exa highlights for the writer and preserve malformed provider replies."""
        try:
            data: object = response.json()
        except (ValueError, RecursionError):
            data = None
        if (
            not isinstance(data, dict)
            or data.get("error")
            or not isinstance(rows := data.get("results"), list)
        ):
            raise ResearchError(
                message("research.engine_unavailable", engine=self.name)
            ) from ProviderFailure(
                {
                    "reason": "invalid_response",
                    **response_body(response, response.content),
                }
            )
        excerpts = []
        for row in rows:
            if isinstance(row, dict) and isinstance(
                highlights := row.get("highlights"), list
            ):
                excerpts.append(
                    {
                        "title": row.get("title"),
                        "url": row.get("url"),
                        "snippet": " ".join(
                            part for part in highlights if isinstance(part, str)
                        ),
                    }
                )
        try:
            return search_result(
                self.name, excerpts, url_key="url", snippet_key="snippet"
            )
        except ResearchError as error:
            raise error from ProviderFailure(
                {"reason": "no_sources", **response_body(response, response.content)}
            )
