"""Connect the optional web research service at startup."""

from __future__ import annotations

import json
from pathlib import Path

from xupon.bootstrap.regional import message as localized
from xupon.conversation.tools import Research
from xupon.features.research.direct import DirectResearch, SearchEngine
from xupon.features.research.errors import ResearchError
from xupon.features.research.settings import (
    DEFAULT_EXA_MODEL,
    ENGINE_LABELS,
    external_searxng_url,
)
from xupon.storage.configuration import profile as stored_profile


class UnavailableResearch:
    """Represent a configured research service that failed startup while allowing other features to run."""

    def __init__(self, message: str) -> None:
        """Retain only the localized startup failure."""
        self.issue = message

    async def search(
        self, query: str, conversation_id: str | None = None
    ) -> dict[str, object]:
        """Raise the original display-safe startup error when the user requests research."""
        raise ResearchError(self.issue)

    def close(self) -> None:
        """Complete the synchronous lifecycle for a service with no acquired resources."""
        pass

    async def aclose(self) -> None:
        """Complete the asynchronous lifecycle for a service with no acquired resources."""
        pass


def _search_engines(config: dict[str, object]) -> DirectResearch:
    """Compose the ordered search engines selected for this installation."""
    names = config.get("engines", ["ddgs", "searxng"])
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(name, str) or name not in ENGINE_LABELS for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Invalid research engine list")
    engines: list[SearchEngine] = []
    for name in names:
        if name == "ddgs":
            from xupon.adapters.research.ddgs.client import DdgsSearch

            engines.append(DdgsSearch())
        elif name == "claude":
            from xupon.adapters.research.claude.client import ClaudeWebSearch
            from xupon.storage import claude_settings

            model = config.get("claude_search_model", claude_settings.TEXT_MODEL)
            if not isinstance(model, str) or not model.strip():
                raise ValueError("Invalid Claude web search model")
            engines.append(ClaudeWebSearch(model.strip()))
        elif name == "openai":
            from xupon.adapters.research.openai.client import OpenAIWebSearch
            from xupon.storage.openai_settings import TEXT_MODEL

            model = config.get("openai_search_model", TEXT_MODEL)
            if not isinstance(model, str) or not model.strip():
                raise ValueError("Invalid OpenAI web search model")
            engines.append(OpenAIWebSearch(model.strip()))
        elif name == "exa":
            from xupon.adapters.research.exa.client import ExaSearch

            engines.append(ExaSearch(config.get("exa_model", DEFAULT_EXA_MODEL)))
        else:
            from xupon.adapters.research.searxng.client import SearxngSearch
            from xupon.adapters.research.searxng.managed import ManagedSearxngSearch

            url = external_searxng_url(config.get("searxng_url"))
            engines.append(SearxngSearch(url) if url else ManagedSearxngSearch())
    return DirectResearch(engines)


def start_research() -> Research | None:
    """Enable research from the local profile or defer a display-safe setup failure."""
    try:
        try:
            config: object = stored_profile("research")
            if config is None:
                config = json.loads(Path("config/research.json").read_text())
        except FileNotFoundError:
            return None
        if (
            not isinstance(config, dict)
            or type(config.get("enabled", False)) is not bool
        ):
            raise ValueError("Invalid research configuration")
        return _search_engines(config) if config.get("enabled") else None
    except Exception:
        return UnavailableResearch(localized("tools.could_not_set_up_research_check"))
