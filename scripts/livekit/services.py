"""Check observable service behavior through the same adapters as the assistant."""

import math
import os
import re
import time
import uuid
from datetime import date
from urllib.parse import urlsplit

from livekit.catalog import Probe
from livekit.checks import ContractError, require


async def route(case: Probe) -> None:
    """Given an explicit Lisbon forecast request and two possible tool branches,
    When Gemini classifies the utterance and selects from the resulting branch,
    Then the validated call targets weather in Lisbon without dispatching a tool.
    Source: docs/engineering/intent-routing.md#follow-a-request
    """
    from xupon.bootstrap.router import build_router
    from xupon.conversation.routing.catalogue import validate_call
    from xupon.conversation.routing.contracts import validate_steps
    from xupon.conversation.routing.steps import specifications
    from xupon.conversation.tools import ToolCall

    router = build_router(os.environ["GOOGLE_CLOUD_PROJECT"])
    text = "What is the weather today in Lisbon, Portugal?"
    routes = ("tools.weather", "tools.calendar")
    try:
        steps = validate_steps(text, await router.classify(text, routes), routes)
        require(len(steps) == 1 and steps[0].path == "tools.weather")
        specs = specifications(steps[0], {})
        candidate = await router.select(steps[0], specs)
        if not isinstance(candidate, ToolCall):
            raise ContractError()
        call = validate_call(candidate, specs)
        require(
            call.name == "consultar_clima"
            and "lisbo" in str(call.arguments.get("local")).lower()
        )
    finally:
        await router.aclose()


async def write(case: Probe) -> None:
    """Given a fictional station name supplied as current tool evidence,
    When the independent text model answers a single question,
    Then the visible reply names that station.
    Source: docs/engineering/intent-routing.md#follow-a-request
    """
    from xupon.adapters.llm.gemini.text import GeminiTextWriter

    writer = GeminiTextWriter(os.environ["GOOGLE_CLOUD_PROJECT"], voice_enabled=False)
    try:
        parts = [
            part
            async for part in writer.write(
                "What is the station called?", (), {"station": "Aster Vale"}
            )
        ]
        require("aster vale" in " ".join("".join(parts).casefold().split()))
    finally:
        await writer.aclose()


async def forecast(case: Probe) -> None:
    """Given Lisbon in Portugal and metric units,
    When Open-Meteo resolves the location and fetches today's forecast,
    Then the normalized record identifies Lisbon and supplies a dated finite temperature.
    Source: docs/guides/features.md#weather-research-and-games
    """
    from xupon.adapters.weather.open_meteo.forecast import OpenMeteo

    data = await OpenMeteo().forecast(
        {"local": "Lisbon", "pais": "PT", "dias_a_frente": 0}
    )
    temp = data.get("temperature")
    require(
        "lisbo" in str(data["location"]).casefold()
        and data.get("temperature_unit") == "°C"
    )
    require(isinstance(temp, (float, int)) and math.isfinite(temp))
    selected = str(data["selected_date"])
    require(
        date.fromisoformat(selected).isoformat() == selected
        and str(data["updated_at"]).startswith(selected)
    )


async def holidays(case: Probe) -> None:
    """Given the Brazilian national calendar for 2024,
    When the holiday adapter fetches that year,
    Then Christmas is present with its date and display name.
    Source: docs/guides/features.md#people-calendar-and-reminders
    """
    from xupon.adapters.holidays.brasilapi.source import BrasilAPI

    rows = await BrasilAPI().fetch(2024)
    require(
        any(r["date"] == "2024-12-25" and "natal" in r["name"].casefold() for r in rows)
    )


async def research(case: Probe) -> None:
    """Given the public Example Domain page and a single bounded research request,
    When the configured research model retrieves evidence,
    Then it names the page and returns its fetched source and the selected model.
    Source: docs/guides/features.md#weather-research-and-games
    """
    from xupon.adapters.research.opencode.client import OpenCodeResearch
    from xupon.adapters.research.opencode.settings import MODEL, load_settings

    settings = load_settings()
    settings.update(
        {
            "enabled": True,
            "prefer_free": False,
            "max_steps": 2,
            "timeout_seconds": 55,
            "startup_timeout_seconds": 20,
        }
    )
    client = OpenCodeResearch(settings)
    try:
        client.start()
        result = await client.search(
            "Fetch https://example.com/ and report the page heading with its source link."
        )
        sources = result.get("sources")
        require(
            result.get("model") == MODEL
            and "example domain" in str(result.get("text")).lower()
        )
        require(
            isinstance(sources, list)
            and any(
                isinstance(s, dict)
                and urlsplit(str(s.get("url"))).hostname
                in ("example.com", "www.example.com")
                for s in sources
            )
        )
    finally:
        await client.aclose()


async def notify(case: Probe) -> None:
    """Given a dedicated test topic and unique reminder sequence,
    When the reminder adapter schedules a future notification,
    Then its acknowledgement matches and cancellation completes before delivery.
    Source: docs/guides/features.md#people-calendar-and-reminders
    """
    from xupon.adapters.notifications.ntfy.delivery import NtfyDelivery

    topic = os.environ["XUPON_LIVE_NTFY_TOPIC"]
    if not re.fullmatch(r"xupon-live-[a-zA-Z0-9_-]{8,64}", topic):
        raise FileNotFoundError("Dedicated test topic")
    sequence = uuid.uuid4().hex
    delivery = NtfyDelivery()
    try:
        delivery.schedule(
            topic,
            sequence,
            "Synthetic reminder",
            "Xupon live test",
            int(time.time()) + 300,
            True,
        )
    finally:
        delivery.cancel(topic, sequence)
