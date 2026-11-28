"""Exercise forecast and routing contracts with synthetic weather data."""

import asyncio
from datetime import datetime, timedelta
import unittest
import httpx
from xupon.adapters.weather.open_meteo.forecast import (
    OpenMeteo,
    WeatherError,
    FORECAST_URL,
    GEOCODING_URL,
    validate_arguments,
)
from tests.support.forecast import forecast_payload


class WeatherAPITests(unittest.IsolatedAsyncioTestCase):
    def api(self, payload=None, geo=None):
        self.requests = []

        async def handle(request):
            self.requests.append(request)
            if str(request.url).startswith(GEOCODING_URL):
                if request.url.params.get("name") == "São Paulo" and geo is None:
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                dict(
                                    name="São Paulo",
                                    admin1="São Paulo",
                                    country="Brasil",
                                    latitude=-23.5505,
                                    longitude=-46.6333,
                                )
                            ]
                        },
                    )
                return httpx.Response(
                    200,
                    json=geo
                    if geo is not None
                    else {
                        "results": [
                            dict(
                                name="Lisboa",
                                admin1="Lisboa",
                                country="Portugal",
                                latitude=38.7,
                                longitude=-9.1,
                            )
                        ]
                    },
                )
            return httpx.Response(200, json=payload or forecast_payload())

        return OpenMeteo(transport=httpx.MockTransport(handle))

    async def test_configured_city_is_geocoded_with_explicit_units(self) -> None:
        """Given a synthetic Open-Meteo service,
        When the configured city is requested,
        Then geocoding and forecast use explicit regional units.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L47-L65
        """
        data = await self.api().forecast(dict(local="", dias_a_frente=0))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0].url.params["name"], "São Paulo")
        self.assertEqual(self.requests[0].url.params["countryCode"], "BR")
        req = self.requests[1]
        self.assertEqual(str(req.url).split("?")[0], FORECAST_URL)
        self.assertEqual(req.url.params["latitude"], "-23.5505")
        self.assertEqual(req.url.params["timezone"], "auto")
        self.assertEqual(req.url.params["temperature_unit"], "celsius")
        self.assertEqual(req.url.params["wind_speed_unit"], "kmh")
        self.assertEqual(data["location"], "São Paulo, Brasil")
        self.assertEqual(data["selected_date"], "2026-11-23")
        self.assertEqual(data["probability"], 10)
        self.assertEqual(data["daily"][0]["probability"], 80)
        self.assertEqual(data["uv_index"], 5.2)
        self.assertEqual(len(data["hourly"]), 24)
        self.assertEqual(len(data["daily"]), 16)
        self.assertNotIn("authorization", req.headers)

    async def test_explicit_city_country_tomorrow_and_last_forecast_day(self) -> None:
        """Given a synthetic Open-Meteo service,
        When a city and country are given for tomorrow or the last supported day,
        Then the correct location and forecast date are selected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L67-L75
        """
        for offset in (1, 15):
            data = await self.api().forecast(
                dict(local="Lisboa", pais="pt", dias_a_frente=offset)
            )
            self.assertEqual(self.requests[0].url.params["name"], "Lisboa")
            self.assertEqual(self.requests[0].url.params["countryCode"], "PT")
            self.assertEqual(self.requests[1].url.params["latitude"], "38.7")
            self.assertEqual(data["location"], "Lisboa, Portugal")
            self.assertEqual(
                data["selected_date"],
                (datetime(2026, 11, 23) + timedelta(days=offset)).date().isoformat(),
            )
            self.assertTrue(
                all(h["time"].startswith(data["selected_date"]) for h in data["hourly"])
            )

    async def test_unknown_city_does_not_silently_use_default(self) -> None:
        """Given a synthetic Open-Meteo service,
        When an explicit city cannot be found,
        Then the default city is not silently substituted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L77-L81
        """
        api = self.api(geo={})
        with self.assertRaisesRegex(WeatherError, "Não encontrei"):
            await api.forecast(dict(local="Cidade inexistente", dias_a_frente=0))
        self.assertEqual(len(self.requests), 1)

    async def test_null_and_missing_metrics_are_unavailable_not_zero(self) -> None:
        """Given a synthetic Open-Meteo service,
        When weather metrics are missing or null,
        Then the forecast marks them unavailable instead of zero.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L83-L92
        """
        raw = forecast_payload()
        raw["current"]["temperature_2m"] = None
        raw["current"]["wind_speed_10m"] = None
        raw["hourly"]["precipitation_probability"] = []
        raw["daily"]["temperature_2m_min"] = []
        data = await self.api(payload=raw).forecast(dict(local="", dias_a_frente=0))
        for key in ("temperature", "wind_speed", "probability"):
            self.assertIsNone(data[key])
        self.assertIsNone(data["daily"][0]["minimum"])

    async def test_http_timeout_invalid_json_and_truncated_data_have_safe_errors(
        self,
    ) -> None:
        """Given a synthetic Open-Meteo service,
        When a request times out or receives invalid or truncated data,
        Then the caller gets a safe error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L94-L105
        """

        async def timeout(request):
            raise httpx.ReadTimeout("private-debug-query", request=request)

        variants = [
            httpx.MockTransport(timeout),
            httpx.MockTransport(lambda r: httpx.Response(429)),
            httpx.MockTransport(lambda r: httpx.Response(200, text="invalid")),
            httpx.MockTransport(lambda r: httpx.Response(200, json={"current": {}})),
        ]
        for transport in variants:
            with self.subTest(transport=transport):
                with self.assertRaises(WeatherError) as caught:
                    await OpenMeteo(transport=transport).forecast(
                        dict(local="", dias_a_frente=0)
                    )
                self.assertNotIn("private-debug-query", str(caught.exception))

    async def test_cancel_inflight_request_propagates(self) -> None:
        """Given a synthetic Open-Meteo service,
        When the active query is cancelled,
        Then cancellation reaches the pending request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L107-L116
        """
        entered = asyncio.Event()

        async def handle(request):
            entered.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            OpenMeteo(transport=httpx.MockTransport(handle)).forecast(
                dict(local="", dias_a_frente=0)
            )
        )
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    def test_rejects_invalid_arguments(self) -> None:
        """Given a synthetic Open-Meteo service,
        When forecast arguments are invalid,
        Then validation rejects them.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_weather.py#L118-L125
        """
        for args in (
            None,
            {},
            dict(local=42, dias_a_frente=0),
            dict(local="", dias_a_frente=-1),
            dict(local="", dias_a_frente=16),
            dict(local="", dias_a_frente=True),
            dict(local="", dias_a_frente=0, pais="Brazil"),
            dict(local="", dias_a_frente=0, url="https://example.org"),
            dict(local="city\ncommand", dias_a_frente=0),
        ):
            with self.subTest(args=args), self.assertRaises(WeatherError):
                validate_arguments(args)
