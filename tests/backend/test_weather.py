"""Contratos Open-Meteo e roteamento sem acesso à rede ou credenciais."""
import asyncio
from datetime import datetime, timedelta
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx

from xupon.conversation.ports import AnswerError
from xupon.conversation.tool_dispatch import stream_with_research
from xupon.adapters.weather.open_meteo.forecast import OpenMeteo, WeatherError, FORECAST_URL, GEOCODING_URL, validate_arguments
from test_research_routing import connection, event, backend


def forecast_payload():
    start = datetime(2026, 11, 23)
    hours = [(start + timedelta(hours=i)).isoformat(timespec='minutes') for i in range(16 * 24)]
    days = [(start + timedelta(days=i)).date().isoformat() for i in range(16)]
    return dict(timezone='America/Sao_Paulo',
                current=dict(time='2026-11-23T15:15', temperature_2m=24.2,
                             apparent_temperature=26.0, relative_humidity_2m=74,
                             is_day=1, weather_code=2, wind_speed_10m=24),
                hourly=dict(time=hours, temperature_2m=[24]*len(hours),
                            precipitation_probability=[10]*len(hours), weather_code=[2]*len(hours),
                            uv_index=[5.2]*len(hours), is_day=[int(6 <= i % 24 < 18) for i in range(len(hours))]),
                daily=dict(time=days, temperature_2m_min=[19]*16, temperature_2m_max=[28]*16,
                           precipitation_probability_max=[80]*16, weather_code=[80]*16,
                           sunrise=[day+'T05:15' for day in days], sunset=[day+'T18:00' for day in days],
                           uv_index_max=[10]*16))


class WeatherAPITests(unittest.IsolatedAsyncioTestCase):
    def api(self, payload=None, geo=None):
        self.requests = []
        async def handle(request):
            self.requests.append(request)
            if str(request.url).startswith(GEOCODING_URL):
                if request.url.params.get('name') == 'São Paulo' and geo is None:
                    return httpx.Response(200, json={'results': [dict(name='São Paulo', admin1='São Paulo',
                        country='Brasil', latitude=-23.5505, longitude=-46.6333)]})
                return httpx.Response(200, json=geo if geo is not None else {
                    'results': [dict(name='Lisboa', admin1='Lisboa', country='Portugal', latitude=38.7, longitude=-9.1)]})
            return httpx.Response(200, json=payload or forecast_payload())
        return OpenMeteo(transport=httpx.MockTransport(handle))

    async def test_configured_city_is_geocoded_with_explicit_units(self):
        data = await self.api().forecast(dict(local='', dias_a_frente=0))
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[0].url.params['name'], 'São Paulo')
        self.assertEqual(self.requests[0].url.params['countryCode'], 'BR')
        req = self.requests[1]
        self.assertEqual(str(req.url).split('?')[0], FORECAST_URL)
        self.assertEqual(req.url.params['latitude'], '-23.5505')
        self.assertEqual(req.url.params['timezone'], 'auto')
        self.assertEqual(req.url.params['temperature_unit'], 'celsius')
        self.assertEqual(req.url.params['wind_speed_unit'], 'kmh')
        self.assertEqual(data['location'], 'São Paulo, Brasil')
        self.assertEqual(data['selected_date'], '2026-11-23')
        self.assertEqual(data['probability'], 10)
        self.assertEqual(data['daily'][0]['probability'], 80)
        self.assertEqual(data['uv_index'], 5.2)
        self.assertEqual(len(data['hourly']), 24)
        self.assertEqual(len(data['daily']), 16)
        self.assertNotIn('authorization', req.headers)

    async def test_explicit_city_country_tomorrow_and_last_forecast_day(self):
        for offset in (1, 15):
            data = await self.api().forecast(dict(local='Lisboa', pais='pt', dias_a_frente=offset))
            self.assertEqual(self.requests[0].url.params['name'], 'Lisboa')
            self.assertEqual(self.requests[0].url.params['countryCode'], 'PT')
            self.assertEqual(self.requests[1].url.params['latitude'], '38.7')
            self.assertEqual(data['location'], 'Lisboa, Portugal')
            self.assertEqual(data['selected_date'], (datetime(2026, 11, 23) + timedelta(days=offset)).date().isoformat())
            self.assertTrue(all(h['time'].startswith(data['selected_date']) for h in data['hourly']))

    async def test_unknown_city_does_not_silently_use_default(self):
        api = self.api(geo={})
        with self.assertRaisesRegex(WeatherError, 'Não encontrei'):
            await api.forecast(dict(local='Cidade inexistente', dias_a_frente=0))
        self.assertEqual(len(self.requests), 1)

    async def test_null_and_missing_metrics_are_unavailable_not_zero(self):
        raw = forecast_payload()
        raw['current']['temperature_2m'] = None
        raw['current']['wind_speed_10m'] = None
        raw['hourly']['precipitation_probability'] = []
        raw['daily']['temperature_2m_min'] = []
        data = await self.api(payload=raw).forecast(dict(local='', dias_a_frente=0))
        for key in ('temperature', 'wind_speed', 'probability'):
            self.assertIsNone(data[key])
        self.assertIsNone(data['daily'][0]['minimum'])

    async def test_http_timeout_invalid_json_and_truncated_data_have_safe_errors(self):
        async def timeout(request):
            raise httpx.ReadTimeout('private-debug-query', request=request)
        variants = [httpx.MockTransport(timeout),
                    httpx.MockTransport(lambda r: httpx.Response(429)),
                    httpx.MockTransport(lambda r: httpx.Response(200, text='invalid')),
                    httpx.MockTransport(lambda r: httpx.Response(200, json={'current': {}}))]
        for transport in variants:
            with self.subTest(transport=transport):
                with self.assertRaises(WeatherError) as caught:
                    await OpenMeteo(transport=transport).forecast(dict(local='', dias_a_frente=0))
                self.assertNotIn('private-debug-query', str(caught.exception))

    async def test_cancel_inflight_request_propagates(self):
        entered = asyncio.Event()
        async def handle(request):
            entered.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(OpenMeteo(transport=httpx.MockTransport(handle)).forecast(dict(local='', dias_a_frente=0)))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

    def test_rejects_invalid_arguments(self):
        for args in (None, {}, dict(local=42, dias_a_frente=0), dict(local='', dias_a_frente=-1),
                     dict(local='', dias_a_frente=16), dict(local='', dias_a_frente=True),
                     dict(local='', dias_a_frente=0, pais='Brazil'),
                     dict(local='', dias_a_frente=0, url='https://example.org'),
                     dict(local='city\ncommand', dias_a_frente=0)):
            with self.subTest(args=args), self.assertRaises(WeatherError):
                validate_arguments(args)


class WeatherRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_weather_bypasses_opencode_preserves_call_and_finishes_without_tools(self):
        research = backend()
        call = dict(functionCall=dict(name='consultar_clima', args=dict(local='', dias_a_frente=1), id='weather-1'),
                    thoughtSignature='opaque-signature')
        weather = SimpleNamespace(forecast=AsyncMock(return_value={'location':'São Paulo', 'temperature':24}))
        responses = [event([{'text':'prefácio indevido'}, call]), event([{'text':'Amanhã há previsão de chuva em São Paulo.'}])]
        async with connection(responses, research) as (api, requests, _):
            api.weather = weather
            intent = Mock()
            output = [item async for item in api.stream('Vai chover amanhã?', on_intent=intent)]
        research.search.assert_not_awaited()
        intent.assert_called_once_with('tool')
        weather.forecast.assert_awaited_once_with(dict(local='', dias_a_frente=1))
        self.assertEqual([i['event'] for i in output if isinstance(i,dict)], ['weather','weather'])
        self.assertEqual([i['phase'] for i in output if isinstance(i,dict)], ['searching','done'])
        self.assertNotIn('prefácio indevido', ''.join(i for i in output if isinstance(i,str)))
        self.assertEqual(requests[1]['contents'][-2]['parts'][1], call)
        self.assertEqual(requests[1]['contents'][-1]['parts'][0]['functionResponse']['id'], 'weather-1')
        self.assertEqual(requests[1]['toolConfig']['functionCallingConfig']['mode'], 'ANY')

    async def test_weather_failure_does_not_ask_llm_to_invent_forecast(self):
        call = dict(functionCall=dict(name='consultar_clima', args=dict(local='xyz', dias_a_frente=0)))
        async with connection([event([call])], None) as (api, requests, _):
            api.weather = SimpleNamespace(forecast=AsyncMock(side_effect=WeatherError('Não encontrei essa cidade.')))
            output = [item async for item in api.stream('Clima em xyz')]
        self.assertEqual(len(requests), 1)
        self.assertEqual(output[1]['phase'], 'error')
        self.assertEqual(output[-1], 'Não encontrei essa cidade.')

    async def test_incomplete_turn_never_offers_or_executes_weather(self):
        call = dict(functionCall=dict(name='consultar_clima', args=dict(local='', dias_a_frente=0)))
        async with connection([event([call])], None) as (api, requests, _):
            api.weather = SimpleNamespace(forecast=AsyncMock())
            with self.assertRaises(AnswerError):
                _ = [item async for item in api.stream('O tempo é...', clarify=True)]
            api.weather.forecast.assert_not_awaited()
        self.assertNotIn('consultar_clima', str(requests[0]['tools']))


class WeatherPipelineTests(unittest.TestCase):
    def test_weather_events_reach_dashboard_without_research_audio_and_keep_final_answer(self):
        from xupon.voice_interaction.turns.pipeline import ResponseRuntime, Turn, Metrics
        from test_pipeline import Answers, FakeHost, Voice, wait_until
        for fail in (False, True):
            with self.subTest(fail=fail):
                class WeatherAnswers(Answers):
                    supports_response_intent = True
                    async def stream(self, text, history, on_intent=None):
                        on_intent('tool')
                        yield dict(event='weather', phase='searching', message='Consultando…')
                        yield dict(event='weather', phase='error' if fail else 'done',
                                   message='Falha na consulta' if fail else '', data=None if fail else {'location':'São Paulo'})
                        yield 'Não consegui consultar.' if fail else 'São Paulo está com 24 graus.'
                events = []
                runtime = ResponseRuntime(FakeHost(), WeatherAnswers(), Voice(), None,
                                          lambda event, **fields: events.append(dict(event=event, **fields)))
                turn = Turn(4, 'Como está o tempo?', [], Metrics(4, '/dev/null'))
                try:
                    runtime.start(turn)
                    self.assertTrue(wait_until(lambda: any(e['event'] == '_response_complete' for e in events)))
                    weather = [e for e in events if e['event'] == 'weather']
                    self.assertEqual([e['id'] for e in weather], [4, 4])
                    self.assertEqual(weather[-1]['phase'], 'error' if fail else 'done')
                    self.assertFalse(turn.research_started.is_set())
                    self.assertFalse(turn.research_found.is_set())
                    self.assertFalse(any(e['event'] == 'research' for e in events))
                    self.assertTrue(any(e['event'] == 'answer' and e['phase'] == 'done' for e in events))
                    complete = next(e for e in events if e['event'] == '_response_complete')
                    self.assertEqual(complete['farewell_kind'], None if fail else 'answered')
                finally:
                    runtime.close()


if __name__ == '__main__':
    unittest.main()
