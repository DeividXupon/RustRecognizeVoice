"""Connect optional research and media capabilities at startup."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xupon.adapters.research.opencode.client import OpenCodeResearch
    from xupon.adapters.media_control.opencode.client import OpenCodePlayTV

from contextlib import suppress

from xupon.bootstrap.protocol import emit
from xupon.bootstrap.regional import message as localized
from xupon.features.research.errors import ResearchError


class UnavailableResearch:
    """Represent a configured research service that failed startup while allowing other features to run."""

    def __init__(self, message: str) -> None:
        """Retain only the localized startup failure."""
        self.issue = message

    async def search(self, query: str, conversation_id: str | None = None) -> dict[str, object]:
        """Raise the original display-safe startup error when the user requests research."""
        raise ResearchError(self.issue)

    def close(self) -> None:
        """Complete the synchronous lifecycle for a service with no acquired resources."""
        pass

    async def aclose(self) -> None:
        """Complete the asynchronous lifecycle for a service with no acquired resources."""
        pass


def start_research() -> OpenCodeResearch | UnavailableResearch | None:
    """Return the started service, None when disabled, or a deferred display-safe failure."""
    from xupon.adapters.research.opencode.client import OpenCodeResearch
    research = None
    try:
        research = OpenCodeResearch()
        if not research.enabled:
            return None
        research.start()
        return research
    except Exception as error:
        if research:
            with suppress(Exception):
                research.close()
        message = (str(error) if isinstance(error, ResearchError) else
                   localized("tools.could_not_set_up_research_check"))
        return UnavailableResearch(message)


def start_play_tv() -> OpenCodePlayTV | None:
    """Start enabled media control and publish a localized notice when configuration fails."""
    from xupon.adapters.media_control.opencode.client import OpenCodePlayTV
    from xupon.features.media_control.service import PlayTVError
    try:
        service = OpenCodePlayTV()
        return service if service.enabled else None
    except Exception as error:
        message = str(error) if isinstance(error, (PlayTVError, ResearchError)) else localized("tools.could_not_set_up_play_tv")
        emit("notice", message=message, error=True)
        return None
