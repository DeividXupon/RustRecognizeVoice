"""Synthetic fixtures for research routing scenarios."""

from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import httpx
from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
from xupon.features.calendar.service import CalendarService
from xupon.conversation.tool_dispatch import FUNCTION
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers
from tests.support.streams import BytesStream


def event(parts, finish="STOP"):
    candidate = {"content": {"role": "model", "parts": parts}}
    if finish is not None:
        candidate["finishReason"] = finish
    return (
        "data: " + json.dumps({"candidates": [candidate]}, ensure_ascii=False) + "\n\n"
    ).encode()


def tool_call(query="previsão do tempo em São Paulo amanhã", **fields):
    return {"functionCall": {"name": FUNCTION, "args": {"consulta": query}, **fields}}


def backend():
    return SimpleNamespace(
        search=AsyncMock(
            return_value={
                "text": "Há previsão de chuva.",
                "sources": [
                    {"title": "Previsão", "url": "https://example.org/previsao"}
                ],
            }
        ),
        aclose=AsyncMock(),
    )


@asynccontextmanager
async def connection(responses, research):
    requests, streams = [], []

    async def handle(request):
        requests.append(json.loads(request.content))
        index = len(requests) - 1
        if index >= len(responses):
            raise AssertionError("Requisição Gemini inesperada")
        response = responses[index]
        stream = (
            response if isinstance(response, BytesStream) else BytesStream([response])
        )
        streams.append(stream)
        return httpx.Response(200, stream=stream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        api = GoogleStreamingAnswers(
            "xupon-test-project",
            auth=Mock(token=AsyncMock(return_value="test-token")),
            client=client,
            research=research,
            weather=OpenMeteo(),
            calendar=CalendarService(),
        )
        yield api, requests, streams
