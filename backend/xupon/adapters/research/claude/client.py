"""Collect public web evidence cited by Anthropic's hosted search tool."""

import httpx

from xupon.adapters.auth.claude import invalid, messages, record
from xupon.bootstrap.regional import regional
from xupon.features.research.direct import search_result
from xupon.features.research.errors import ResearchError
from xupon.storage.claude_settings import TEXT_MODEL
from xupon.storage.spans import measure


def _citations(content: object) -> list[dict[str, object]]:
    """Match inline citations to URLs actually returned by the hosted search."""
    if not isinstance(content, list):
        return []
    results: dict[str, object] = {}
    citations = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "web_search_tool_result" and isinstance(
            items := block.get("content"), list
        ):
            for item in items:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "web_search_result"
                    and isinstance(url := item.get("url"), str)
                ):
                    results[url] = item.get("title")
        if block.get("type") == "text" and isinstance(
            refs := block.get("citations"), list
        ):
            for ref in refs:
                if (
                    isinstance(ref, dict)
                    and ref.get("type") == "web_search_result_location"
                    and isinstance(url := ref.get("url"), str)
                ):
                    citations.append((url, ref.get("cited_text") or block.get("text")))
    return [
        {"url": url, "title": results[url], "snippet": snippet}
        for url, snippet in citations
        if url in results
    ]


class ClaudeWebSearch:
    """Search with one hosted lookup and return normalized public sources to the writer."""

    name = "Claude"

    def __init__(
        self,
        model: str = TEXT_MODEL,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Resolve authentication only when this engine is reached in the cascade."""
        self.model = model
        self._transport = transport

    @measure("claude", "research")
    async def search(self, query: str) -> dict[str, object]:
        """Send the public query with its configured country and require grounded citations."""
        tool: dict[str, object] = {
            "type": "web_search_20250305",
            "name": "web_search",
            "max_uses": 1,
        }
        if country := regional().speech_country:
            tool["user_location"] = {"type": "approximate", "country": country}
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": 2048,
            "tools": [tool],
            "system": "Search the public web once for the given query and cite the results inline. Keep the answer concise.",
            "messages": [{"role": "user", "content": query}],
        }
        async with (
            httpx.AsyncClient(
                transport=self._transport, timeout=httpx.Timeout(55, connect=5)
            ) as client,
            messages(client, payload, ResearchError, 60) as response,
        ):
            raw = await response.aread()
            data = record(response, raw, ResearchError)
            if data.get("stop_reason") != "end_turn":
                invalid(response, raw, ResearchError, "incomplete_search")
            try:
                return search_result(
                    self.name,
                    _citations(data.get("content")),
                    url_key="url",
                    snippet_key="snippet",
                )
            except ResearchError:
                invalid(response, raw, ResearchError, "no_sources")
