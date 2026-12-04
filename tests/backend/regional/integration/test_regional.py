"""Exercise independent language, geography and unit preferences without network calls."""

from tests.support import CHECKOUT
import asyncio
import json
import subprocess
import sys
import unittest
from pathlib import Path
from string import Formatter
from tempfile import TemporaryDirectory
import httpx
from xupon.adapters.weather.open_meteo.forecast import (
    GEOCODING_URL,
    OpenMeteo,
    WeatherError,
)
from xupon.bootstrap.regional import catalog, load_settings, message
from xupon.features.calendar.english import event_confirmation
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import CalendarService
from xupon.voice_interaction.speech_output.cue_profiles import (
    BUNDLED,
    profiles,
    settings_for,
)
from tests.support.household import preferences


class RegionalTests(unittest.TestCase):
    def test_direct_python_uses_bundled_catalog_until_local_or_explicit_override(
        self,
    ) -> None:
        """Given an installation with configurable regional settings,
        When Python starts directly with bundled, local or explicit catalogs,
        Then the correct override takes precedence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L39-L54
        """
        with TemporaryDirectory() as directory:
            root = Path(directory)
            env = {"XUPON_ROOT": directory, "PYTHONPATH": str(CHECKOUT / "backend")}
            command = [
                sys.executable,
                "-c",
                "from xupon.bootstrap.regional import message; print(message('weather.clear'))",
            ]

            def read_label() -> str:
                return subprocess.check_output(
                    command, cwd=root, env=env, text=True
                ).strip()

            self.assertEqual(read_label(), "Clear sky")
            for target, label in (
                (root, "Local sky"),
                (root / "explicit", "Explicit sky"),
            ):
                (target / "locales").mkdir(parents=True)
                (target / "locales/en.json").write_text(
                    json.dumps({"weather.clear": label})
                )
                if target != root:
                    env["XUPON_RESOURCES"] = str(target)
                self.assertEqual(read_label(), label)

    def test_clean_defaults_and_catalog_parity(self) -> None:
        """Given an installation with configurable regional settings,
        When a clean installation loads its locales,
        Then English defaults apply and the catalogs have matching keys.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L56-L68
        """
        with preferences() as prefs:
            self.assertEqual(
                (prefs.ui_language, prefs.speech_language, prefs.units),
                ("en", "en-US", "metric"),
            )
            self.assertEqual((prefs.weather_location, prefs.holiday_region), ("", ""))
            self.assertEqual(message("weather.clear"), "Clear sky")
            self.assertIn(
                "Speak en-US",
                message(
                    "assistant.prompt", spoken=True, language=prefs.speech_language
                ),
            )
            english, portuguese = catalog("en"), catalog("pt-BR")
            self.assertEqual(english.keys(), portuguese.keys())
            for key in english:
                formats = [
                    {
                        name
                        for _, name, _, _ in Formatter().parse(values[key])
                        if name is not None
                    }
                    for values in (english, portuguese)
                ]
                self.assertEqual(*formats, msg=key)
            self.assertEqual(
                settings_for(profiles({"audio_cue_profiles": {}})[BUNDLED])["presets"][
                    0
                ]["script"],
                "Just a moment.",
            )

    def test_environment_overrides_one_field_without_changing_the_local_profile(
        self,
    ) -> None:
        """Given an installation with configurable regional settings,
        When one environment override is supplied,
        Then only that setting changes and the saved profile is preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L70-L79
        """
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "regional.json"
            local = {
                "ui_language": "en",
                "speech_language": "pt-BR",
                "timezone": "Europe/London",
                "weather_location": "London, GB",
                "holiday_region": "BR",
                "units": "metric",
            }
            profile.write_text(json.dumps(local))
            prefs = load_settings(Path(directory), {"XUPON_UNITS": "imperial"})
            self.assertEqual(
                (prefs.ui_language, prefs.speech_code, prefs.timezone),
                ("en", "pt", "Europe/London"),
            )
            self.assertEqual(
                (prefs.weather_location, prefs.holiday_region, prefs.units),
                ("London, GB", "BR", "imperial"),
            )
            self.assertEqual(json.loads(profile.read_text()), local)

    def test_speech_and_display_have_independent_catalogs(self) -> None:
        """Given an installation with configurable regional settings,
        When speech and display languages differ,
        Then each uses its own catalog.

        Source: docs/engineering/voice-interaction.md#bundled-audio-cues
        """
        with preferences(
            ui_language="en", speech_language="pt-BR", timezone="Australia/Sydney"
        ):
            self.assertEqual(message("weather.clear"), "Clear sky")
            self.assertEqual(
                message("weather.ask_city", spoken=True),
                "Para qual cidade você quer a previsão?",
            )
            self.assertIn(
                "Mantenha um tom calmo e cordial",
                message("personality.default.text", spoken=True),
            )
            self.assertEqual(
                settings_for(profiles({"audio_cue_profiles": {}})[BUNDLED])["presets"][
                    0
                ]["script"],
                "Só um instante.",
            )

    def test_legacy_direct_launch_preserves_household_and_overrides(self) -> None:
        """Given an installation with configurable regional settings,
        When a legacy launch reads a household profile and overrides,
        Then its regional choices survive.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L87-L97
        """
        with TemporaryDirectory() as directory:
            config = Path(directory)
            original = '{"language_code":"pt","voice_id":"unmodified"}'
            (config / "tts.json").write_text(original)
            prefs = load_settings(config, {"XUPON_UI_LANGUAGE": "EN_gb"})
            self.assertEqual(
                (prefs.ui_language, prefs.speech_language, prefs.holiday_region),
                ("en", "pt-BR", "BR"),
            )
            self.assertEqual(prefs.timezone, "America/Sao_Paulo")
            self.assertEqual(
                load_settings(config, {"XUPON_UI_LANGUAGE": "pt"}).ui_language, "pt-BR"
            )
            self.assertFalse((config / "regional.json").exists())
            self.assertEqual((config / "tts.json").read_text(), original)

    def test_english_local_commands_and_generic_identity(self) -> None:
        """Given an installation with configurable regional settings,
        When English local commands run with a generic identity,
        Then commands and identity text use the English locale.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L99-L114
        """
        from types import SimpleNamespace
        from xupon.features.people.workflow import PeopleTurn, spoken_identity
        from xupon.conversation.memory import requests_new_conversation

        with preferences(speech_language="en-GB"):
            self.assertEqual(spoken_identity("My name is Jo Rivera"), "jo rivera")
            self.assertEqual(
                PeopleTurn.name_question({"id": "person42", "name": "Jo Rivera"}),
                "Are you Jo Rivera?",
            )
            for text, action in (
                ("open notification settings", "mostrar_configuracao"),
                ("I received the ntfy test", "confirmar_recebimento"),
                ("I did not receive the test notification", None),
                ("resend the ntfy test", "reenviar_teste"),
            ):
                actor = SimpleNamespace(question=text, previous="")
                self.assertEqual(
                    PeopleTurn.requested_notification_action(actor), action
                )
            self.assertTrue(
                requests_new_conversation("Please start a new conversation")
            )
            self.assertFalse(
                requests_new_conversation("Do not start a new conversation")
            )

    def test_invalid_values_fail_before_external_services_start(self) -> None:
        """Given an installation with configurable regional settings,
        When regional settings contain invalid values,
        Then startup fails before opening external services.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L116-L121
        """
        with TemporaryDirectory() as directory:
            for key, bad in (
                ("UNITS", "kelvin"),
                ("TIMEZONE", "../secret"),
                ("SPEECH_LANGUAGE", "pt_Br"),
                ("HOLIDAY_REGION", "Brazil"),
                ("UI_LANGUAGE", "xx"),
                ("WEATHER_LOCATION", "a\nb"),
            ):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    load_settings(Path(directory), {f"XUPON_{key}": bad})

    def test_no_silent_geolocation_or_brazilian_cache_for_another_country(self) -> None:
        """Given an installation with configurable regional settings,
        When the installation selects another country,
        Then it avoids silent geolocation and Brazilian holiday-cache reuse.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L123-L132
        """

        def no_network(request: httpx.Request) -> httpx.Response:
            self.fail(f"An unconfigured feature made a request to {request.url.host}")

        with preferences(timezone="Europe/London", holiday_region="GB"):
            transport = httpx.MockTransport(no_network)
            with self.assertRaisesRegex(WeatherError, "Which city"):
                asyncio.run(
                    OpenMeteo(transport).forecast({"local": "", "dias_a_frente": 0})
                )
            holidays, warning = asyncio.run(
                CalendarService(holiday_source=BrasilAPI(transport)).holidays(2026)
            )
            self.assertEqual(holidays, [])
            self.assertIn("GB", warning)

    def test_forecast_configured_city_and_units_are_sent_to_open_meteo(self) -> None:
        """Given an installation with configurable regional settings,
        When a forecast is requested with configured city and units,
        Then the Open-Meteo requests carry the chosen settings.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L134-L151
        """
        from tests.support.forecast import forecast_payload

        requests: list[httpx.Request] = []

        def serve(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if str(request.url).startswith(GEOCODING_URL):
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {"name": "London", "latitude": 51.5, "longitude": 0.1}
                        ]
                    },
                )
            return httpx.Response(200, json=forecast_payload())

        with preferences(
            weather_location="London, GB", units="imperial", speech_language="pt-BR"
        ):
            result = asyncio.run(
                OpenMeteo(httpx.MockTransport(serve)).forecast(
                    {"local": "", "dias_a_frente": 0}
                )
            )
        self.assertEqual(requests[0].url.params["countryCode"], "GB")
        self.assertEqual(requests[0].url.params["language"], "en")
        self.assertEqual(requests[1].url.params["temperature_unit"], "fahrenheit")
        self.assertEqual(requests[1].url.params["wind_speed_unit"], "mph")
        self.assertEqual(
            (result["units"], result["temperature_unit"], result["wind_unit"]),
            ("imperial", "°F", "mph"),
        )

    def test_calendar_confirmation_preserves_stored_title_and_time(self) -> None:
        """Given an installation with configurable regional settings,
        When a saved event is confirmed in another locale,
        Then its stored title and time are preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_regional.py#L153-L155
        """
        spoken = event_confirmation(
            "created", {"title": "Dentist", "date": "2026-11-29", "time": "09:30"}
        )
        self.assertEqual(spoken, "Added “Dentist” on 2026-11-29, at 09:30.")
