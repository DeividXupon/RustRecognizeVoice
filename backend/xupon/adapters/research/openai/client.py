"""Request web-grounded evidence from the OpenAI Responses API."""

import asyncio
import re

import httpx

from xupon.adapters.auth.openai import API, headers
from xupon.bootstrap.regional import message, regional
from xupon.features.research.direct import search_result
from xupon.features.research.errors import ResearchError
from xupon.storage.openai_settings import TEXT_MODEL
from xupon.storage.provider_details import (
    ProviderFailure,
    read_error_response,
    response_body,
)
from xupon.storage.spans import measure


def _citations(data: object) -> list[dict[str, object]]:
    """Pair URL annotations with nearby cited text only after an actual web lookup."""
    if (
        not isinstance(data, dict)
        or data.get("status") != "completed"
        or not isinstance(output := data.get("output"), list)
    ):
        return []
    items = [item for item in output if isinstance(item, dict)]
    if not any(
        item.get("type") == "web_search_call" and item.get("status") == "completed"
        for item in items
    ):
        return []
    rows = []
    for item in items:
        if item.get("type") != "message" or not isinstance(
            parts := item.get("content"), list
        ):
            continue
        for part in parts:
            if (
                not isinstance(part, dict)
                or part.get("type") != "output_text"
                or not isinstance(text := part.get("text"), str)
                or not isinstance(annotations := part.get("annotations"), list)
            ):
                continue
            for citation in annotations:
                if (
                    not isinstance(citation, dict)
                    or citation.get("type") != "url_citation"
                ):
                    continue
                start, end = citation.get("start_index"), citation.get("end_index")
                if (
                    type(start) is not int
                    or type(end) is not int
                    or not 0 <= start <= end <= len(text)
                ):
                    continue
                line = text.rfind("\n", 0, start) + 1
                excerpt = text[max(line, start - 480) : end]
                excerpt = re.sub(r"\[([^\]]*)\]\(https?://[^)]+\)", r"\1", excerpt)
                rows.append(
                    {
                        "url": citation.get("url"),
                        "title": citation.get("title"),
                        "snippet": excerpt,
                    }
                )
    return rows


class OpenAIWebSearch:
    """Collect cited public passages for the independently selected reply writer."""

    name = "OpenAI"

    def __init__(
        self,
        model: str = TEXT_MODEL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Bind the search model and defer authentication until this cascade attempt."""
        self.model = model
        self._transport = transport

    @measure("openai", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Require web search and URL citations before accepting generated evidence."""
        tool: dict[str, object] = {"type": "web_search"}
        if country := regional().speech_country:
            tool["user_location"] = {"type": "approximate", "country": country}
        payload = {
            "model": self.model,
            "tools": [tool],
            "tool_choice": "required",
            "store": False,
            "instructions": "Search the public web. Give concise factual evidence, one cited passage per line, with inline URL citations.",
            "input": query,
        }
        unavailable = message("research.engine_unavailable", engine=self.name)
        try:
            # A hosted search includes retrieval and generation in the same request.
            async with (
                asyncio.timeout(30),
                httpx.AsyncClient(
                    transport=self._transport, timeout=httpx.Timeout(30, connect=5)
                ) as client,
                client.stream(
                    "POST",
                    f"{API}/responses",
                    headers=headers(ResearchError),
                    json=payload,
                ) as response,
            ):
                if not response.is_success:
                    raise ResearchError(unavailable) from ProviderFailure(
                        {"reason": "http_error", **await read_error_response(response)}
                    )
                raw = await response.aread()
                try:
                    return search_result(
                        self.name,
                        _citations(response.json()),
                        url_key="url",
                        snippet_key="snippet",
                    )
                except (ValueError, ResearchError) as error:
                    raise ResearchError(unavailable) from ProviderFailure(
                        {
                            "reason": "invalid_response"
                            if isinstance(error, ValueError)
                            else "no_sources",
                            **response_body(response, raw),
                        }
                    )
        except (TimeoutError, httpx.HTTPError) as error:
            raise ResearchError(unavailable) from error
