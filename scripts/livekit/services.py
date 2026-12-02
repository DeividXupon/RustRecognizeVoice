"""Check observable service behavior through the same adapters as the assistant."""

import asyncio
import math
import os
import re
import time
import uuid
from datetime import date

from livekit.catalog import Probe
from livekit.checks import require
from xupon.conversation.routing.contracts import StructuredModel
from xupon.conversation.routing.replies import TextWriter


async def route(case: Probe) -> None:
    """Given an explicit Lisbon forecast request and two possible tool branches,
    When Gemini understands the goal and proposes a tool through the policy,
    Then the validated call targets weather in Lisbon without dispatching a tool.
    Source: docs/engineering/intent-routing.md#follow-a-request
    """
    from xupon.bootstrap.router import build_router

    await check_route(build_router(os.environ["GOOGLE_CLOUD_PROJECT"]))


async def route_kilo(case: Probe) -> None:
    """Given a synthetic Lisbon forecast request and the default free Kilo router,
    When Kilo understands the goal and proposes a tool through the policy,
    Then the validated call targets Lisbon without dispatching a tool.
    Source: docs/engineering/intent-routing.md#follow-a-request
    """
    from xupon.bootstrap.providers import ProviderSettings
    from xupon.bootstrap.router import build_router

    await check_route(build_router(None, settings=ProviderSettings(router="kilo")))


async def route_with_api_key(case: Probe) -> None:
    """Given a synthetic Lisbon forecast request and the selected provider's default model,
    When the authenticated model understands the goal and proposes a tool through the policy,
    Then the validated call targets Lisbon without dispatching a tool.
    Source: docs/engineering/live-tests.md#intent-provider-contracts
    """
    from xupon.bootstrap.providers import ProviderSettings
    from xupon.bootstrap.router import build_router

    await check_route(
        build_router(None, settings=ProviderSettings(router=case.account))
    )


async def check_route(router: StructuredModel) -> None:
    """Verify semantic intent and a schema-validated policy action without dispatching it."""
    from xupon.conversation.requests.actions import grounded_action
    from xupon.conversation.requests.contracts import Input, RequestContext
    from xupon.conversation.requests.semantics import Semantics
    from xupon.conversation.routing.catalogue import tools_for

    text = "What is the weather today in Lisbon, Portugal?"
    semantics = Semantics(router)
    item = Input(text, text)
    request = RequestContext(uuid.uuid4().hex, [item], max_replans=0)
    specs = (*tools_for("tools.weather"), *tools_for("tools.calendar"))
    try:
        resolution = await semantics.resolve(item, (), "", None)
        request.resolutions.append(resolution)
        intent = await semantics.understand(resolution, (), "", None)
        require(intent.intent == "information_retrieval")
        request.intents.append(intent)
        policy = await semantics.decide(request, specs, {"speaker_recognized": False})
        proposal = policy.steps[0]
        require(proposal.decision == "execute_tool")
        approved = grounded_action(
            proposal, specs, (text,), text, action_intended=False
        )
        call = approved.tool.call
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
    await check_writer(writer)


async def write_kilo(case: Probe) -> None:
    """Given a synthetic station name and the public free Kilo model,
    When the writer streams an answer using the supplied evidence,
    Then the answer names the station without an API key.
    Source: docs/guides/providers.md#connect-kilo-gateway
    """
    from xupon.adapters.llm.kilo.text import KiloTextWriter

    await check_writer(KiloTextWriter(voice_enabled=False))


async def write_claude(case: Probe) -> None:
    """Given a fictional station name supplied as current tool evidence,
    When Claude streams the response to a synthetic question,
    Then the visible reply names that station.
    Source: docs/guides/providers.md#claude
    """
    from xupon.adapters.llm.claude.text import ClaudeTextWriter

    await check_writer(ClaudeTextWriter(voice_enabled=False))


async def write_openai(case: Probe) -> None:
    """Given a fictional station name supplied as evidence,
    When the OpenAI Responses writer streams a reply,
    Then its visible text names the station.
    Source: docs/guides/providers.md#openai
    """
    from xupon.adapters.llm.openai.text import OpenAITextWriter

    await check_writer(OpenAITextWriter(voice_enabled=False))


async def check_writer(writer: TextWriter) -> None:
    """Require the visible stream to name the station supplied as tool evidence."""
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
    Source: docs/guides/features.md#weather-and-web-research
    """
    import httpx

    from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
    from xupon.features.weather.forecast import WeatherError

    provider = OpenMeteo()
    arguments: dict[str, object] = {"local": "Lisbon", "pais": "PT", "dias_a_frente": 0}
    try:
        data = await provider.forecast(arguments)
    except WeatherError as error:
        cause = error.__cause__
        status = (
            cause.response.status_code
            if isinstance(cause, httpx.HTTPStatusError)
            else None
        )
        if status not in (429, 500, 502, 503, 504) and not isinstance(
            cause,
            (
                TimeoutError,
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
            ),
        ):
            raise
        # Both requests are read-only. Give the public endpoint time to recover.
        await asyncio.sleep(3)
        data = await provider.forecast(arguments)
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
