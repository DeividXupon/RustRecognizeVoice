"""Previsão Open-Meteo: somente endpoints públicos fixos, sem credenciais."""

import asyncio
from datetime import datetime, timedelta
import math
import re
from zoneinfo import ZoneInfo

import httpx

FUNCTION = "consultar_clima"
DECLARATION = {
    "name": FUNCTION,
    "description": "Consulta condições atuais e previsão do tempo no Open-Meteo. Padrão: cidade de São Paulo, Brasil. Use para temperatura, chuva, vento, umidade e previsão local, em vez de consultar_web.",
    "parameters": {"type": "OBJECT", "properties": {
        "local": {"type": "STRING", "description": "Cidade, opcionalmente seguida de estado ou país após vírgula. Vazio quando não informado: São Paulo. Resolva referências explícitas pelo histórico."},
        "pais": {"type": "STRING", "description": "Código ISO de duas letras, se o país foi informado (BR, PT, US etc.); vazio caso contrário."},
        "dias_a_frente": {"type": "INTEGER", "description": "0 para hoje/agora, 1 amanhã, 2 depois de amanhã; até 15. Use o dia inicial solicitado."},
    }, "required": ["local", "dias_a_frente"]},
}
INSTRUCTION = (
    " Para condições do tempo e previsão local, use consultar_clima, não consultar_web nem dados de memória. "
    "Sem cidade informada, use São Paulo, Brasil, sem perguntar onde o usuário está. "
    "Para uma continuação explícita como 'e lá amanhã?', resolva a cidade pelo histórico. "
    "Para uma nova pergunta sem lugar, volte ao padrão São Paulo. "
    "Perguntas conceituais sobre meteorologia não precisam de consulta. "
    "A previsão disponível vai de hoje até 15 dias à frente; para datas passadas ou além desse horizonte, "
    "explique o limite, sem substituir a data pedida. Os dias são relativos à data local da cidade consultada. "
    "Aguarde o resultado antes de responder. Informe a cidade e o período; responda só ao que foi pedido. "
    "Não confunda temperatura atual com mínima/máxima ou chance de chuva horária com diária. "
    "Valores nulos são indisponíveis, nunca zero. Não invente informações. "
    "O painel mostra a fonte Open-Meteo; não leia URLs em voz alta."
)
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
DEFAULT_LOCATION = {"name": "São Paulo", "admin1": "São Paulo", "country": "Brasil",
                    "latitude": -23.5505, "longitude": -46.6333}


class WeatherError(RuntimeError):
    pass


def instruction():
    now = datetime.now(ZoneInfo("America/Sao_Paulo"))
    return INSTRUCTION + f" Data e hora de referência em São Paulo: {now.isoformat(timespec='minutes')}."


def condition(code):
    if code == 0:
        return "Céu limpo"
    if code in (1, 2):
        return "Parcialmente nublado"
    if code == 3:
        return "Nublado"
    if code in (45, 48):
        return "Nevoeiro"
    if code in (51, 53, 55, 56, 57):
        return "Garoa"
    if code in (61, 63, 65, 66, 67):
        return "Chuva"
    if code in (71, 73, 75, 77, 85, 86):
        return "Neve"
    if code in (80, 81, 82):
        return "Pancadas de chuva"
    if code in (95, 96, 99):
        return "Trovoadas"
    return "Condição indisponível"


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def label(value):
    return "".join(c for c in str(value or "") if c.isprintable())[:160]


def weather_code(value):
    return value if type(value) is int and 0 <= value <= 99 else None


def validate_arguments(args):
    if (not isinstance(args, dict) or not {"local", "dias_a_frente"} <= set(args)
            or set(args) - {"local", "pais", "dias_a_frente"}
            or not isinstance(args["local"], str) or len(args["local"]) > 160
            or any(not c.isprintable() for c in args["local"])
            or type(args["dias_a_frente"]) is not int or not 0 <= args["dias_a_frente"] <= 15
            or not isinstance(args.get("pais", ""), str)
            or not re.fullmatch(r"(?:[A-Za-z]{2})?", args.get("pais", ""))):
        raise WeatherError("O pedido de clima retornou uma cidade ou período inválido.")
    return args["local"].strip(), args.get("pais", "").upper(), args["dias_a_frente"]


class OpenMeteo:
    def __init__(self, transport=None):
        self.transport = transport

    async def forecast(self, args):
        city, country, offset = validate_arguments(args)
        try:
            async with asyncio.timeout(20):
                async with httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(8, connect=4),
                                             follow_redirects=False) as client:
                    location = DEFAULT_LOCATION
                    if city:
                        params = {"name": city, "count": 1, "language": "pt", "format": "json"}
                        if country:
                            params["countryCode"] = country
                        geo = await self._get(client, GEOCODING_URL, params)
                        results = geo.get("results")
                        if not results:
                            raise WeatherError("Não encontrei essa cidade. Informe a cidade e o estado ou país.")
                        location = results[0]
                    lat, lon = number(location.get("latitude")), number(location.get("longitude"))
                    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
                        raise WeatherError("A localização retornada pelo Open-Meteo é inválida.")
                    data = await self._get(client, FORECAST_URL, {
                        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 16,
                        "temperature_unit": "celsius", "wind_speed_unit": "kmh", "precipitation_unit": "mm",
                        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,weather_code,wind_speed_10m",
                        "hourly": "temperature_2m,precipitation_probability,weather_code,uv_index,is_day",
                        "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,uv_index_max,precipitation_probability_max",
                    })
                    return normalize(data, location, offset)
        except WeatherError:
            raise
        except (httpx.HTTPError, TimeoutError) as error:
            raise WeatherError("Não consegui consultar o Open-Meteo agora. Tente novamente em instantes.") from error
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as error:
            raise WeatherError("O Open-Meteo retornou dados incompletos ou inválidos.") from error

    @staticmethod
    async def _get(client, url, params):
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            raise WeatherError("O Open-Meteo não conseguiu atender à consulta.")
        return data


def normalize(data, location, offset):
    current = data["current"]
    now = datetime.fromisoformat(current["time"])
    selected = (now.date() + timedelta(days=offset)).isoformat()
    hourly, daily = data["hourly"], data["daily"]

    def value(block, key, index):
        values = block.get(key, [])
        return values[index] if index < len(values) else None

    days = []
    for i, date in enumerate(daily["time"]):
        code = weather_code(value(daily, "weather_code", i))
        days.append({"date": date, "minimum": number(value(daily, "temperature_2m_min", i)),
                     "maximum": number(value(daily, "temperature_2m_max", i)),
                     "probability": number(value(daily, "precipitation_probability_max", i)),
                     "uv_index": number(value(daily, "uv_index_max", i)),
                     "sunrise": label(value(daily, "sunrise", i)), "sunset": label(value(daily, "sunset", i)),
                     "condition": condition(code), "code": code})
    if selected not in [day["date"] for day in days]:
        raise WeatherError("A previsão não está disponível para o dia solicitado.")
    hours = []
    probability, uv = None, None
    for i, time in enumerate(hourly["time"]):
        moment = datetime.fromisoformat(time)
        if moment.replace(minute=0) == now.replace(minute=0, second=0, microsecond=0):
            probability = number(value(hourly, "precipitation_probability", i))
            uv = number(value(hourly, "uv_index", i))
        if time[:10] == selected:
            code = weather_code(value(hourly, "weather_code", i))
            hours.append({"time": time, "temperature": number(value(hourly, "temperature_2m", i)),
                          "probability": number(value(hourly, "precipitation_probability", i)),
                          "condition": condition(code), "code": code,
                          "is_day": value(hourly, "is_day", i) == 1})
    names = list(dict.fromkeys(filter(None, (label(location.get(k)) for k in ("name", "admin1", "country")))))
    return {"location": ", ".join(names), "timezone": label(data.get("timezone")),
            "updated_at": current["time"], "selected_date": selected,
            "temperature": number(current.get("temperature_2m")),
            "apparent_temperature": number(current.get("apparent_temperature")),
            "humidity": number(current.get("relative_humidity_2m")),
            "wind_speed": number(current.get("wind_speed_10m")),
            "probability": probability, "uv_index": uv,
            "condition": condition(current.get("weather_code")), "code": weather_code(current.get("weather_code")),
            "is_day": current.get("is_day") == 1, "hourly": hours, "daily": days,
            "source": "https://open-meteo.com/"}
