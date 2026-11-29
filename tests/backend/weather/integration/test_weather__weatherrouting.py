"""Exercise forecast and routing contracts with synthetic weather data."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from xupon.conversation.ports import AnswerError
from xupon.adapters.weather.open_meteo.forecast import WeatherError
from tests.support.tool_stream import connection, event, backend


class WeatherRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_weather_bypasses_web_research_preserves_call_and_finishes_without_tools(
        self,
    ) -> None:
        """Given a turn routed to weather,
        When a valid forecast is returned,
        Then the original call is preserved and the final writer has no tools or research request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L129-L147
        """
        research = backend()
        call = dict(
            functionCall=dict(
                name="consultar_clima",
                args=dict(local="", dias_a_frente=1),
                id="weather-1",
            ),
            thoughtSignature="opaque-signature",
        )
        weather = SimpleNamespace(
            forecast=AsyncMock(
                return_value={"location": "São Paulo", "temperature": 24}
            )
        )
        responses = [
            event([{"text": "prefácio indevido"}, call]),
            event([{"text": "Amanhã há previsão de chuva em São Paulo."}]),
        ]
        async with connection(responses, research) as (api, requests, _):
            api.weather = weather
            intent = Mock()
            output = [
                item
                async for item in api.stream("Vai chover amanhã?", on_intent=intent)
            ]
        research.search.assert_not_awaited()
        intent.assert_called_once_with("tool")
        weather.forecast.assert_awaited_once_with(dict(local="", dias_a_frente=1))
        self.assertEqual(
            [i["event"] for i in output if isinstance(i, dict)], ["weather", "weather"]
        )
        self.assertEqual(
            [i["phase"] for i in output if isinstance(i, dict)], ["searching", "done"]
        )
        self.assertNotIn(
            "prefácio indevido", "".join(i for i in output if isinstance(i, str))
        )
        self.assertEqual(requests[1]["contents"][-2]["parts"][1], call)
        self.assertEqual(
            requests[1]["contents"][-1]["parts"][0]["functionResponse"]["id"],
            "weather-1",
        )
        self.assertEqual(
            requests[1]["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )

    async def test_weather_failure_does_not_ask_llm_to_invent_forecast(self) -> None:
        """Given a turn routed to weather,
        When forecast retrieval fails,
        Then the model cannot invent a substitute forecast.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L149-L156
        """
        call = dict(
            functionCall=dict(
                name="consultar_clima", args=dict(local="xyz", dias_a_frente=0)
            )
        )
        async with connection([event([call])], None) as (api, requests, _):
            api.weather = SimpleNamespace(
                forecast=AsyncMock(
                    side_effect=WeatherError("Não encontrei essa cidade.")
                )
            )
            output = [item async for item in api.stream("Clima em xyz")]
        self.assertEqual(len(requests), 1)
        self.assertEqual(output[1]["phase"], "error")
        self.assertEqual(output[-1], "Não encontrei essa cidade.")

    async def test_incomplete_turn_never_offers_or_executes_weather(self) -> None:
        """Given a turn routed to weather,
        When the user's turn is incomplete,
        Then weather is neither offered nor executed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L158-L165
        """
        call = dict(
            functionCall=dict(
                name="consultar_clima", args=dict(local="", dias_a_frente=0)
            )
        )
        async with connection([event([call])], None) as (api, requests, _):
            api.weather = SimpleNamespace(forecast=AsyncMock())
            with self.assertRaises(AnswerError):
                _ = [item async for item in api.stream("O tempo é...", clarify=True)]
            api.weather.forecast.assert_not_awaited()
        self.assertNotIn("consultar_clima", str(requests[0]["tools"]))
