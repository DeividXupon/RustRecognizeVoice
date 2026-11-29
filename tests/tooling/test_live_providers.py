"""Offline regression checks for selecting, isolating and reporting live contracts."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from livekit.catalog import CASES, ROOT, validate_coverage
from livekit.checks import Outcome
from livekit.hardware import validate_device
from livekit.runner import environment, invoke, record, report


class LiveProviderTests(unittest.TestCase):
    """Protect the runner boundary without credentials, network access or hardware."""

    def test_uncovered_adapter_rejected(self) -> None:
        """Given a new provider with no evidence in the live catalog,
        When the offline gate scans adapter directories,
        Then it names the uncovered provider and fails validation.
        Source: docs/engineering/live-tests.md#register-an-adapter
        """
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for path in (ROOT / "backend/xupon/adapters").glob("*/*/__init__.py"):
                target = root / path.relative_to(ROOT / "backend/xupon/adapters")
                target.parent.mkdir(parents=True)
                target.touch()
            validate_coverage(root)
            new = root / "stt" / "new_api"
            new.mkdir()
            (new / "adapter.py").touch()
            with self.assertRaisesRegex(ValueError, "stt/new_api"):
                validate_coverage(root)

    def test_provider_credentials_are_scoped(self) -> None:
        """Given a shell with two provider keys and a private home,
        When a transcription probe is prepared,
        Then only the selected key is copied and config comes from public templates.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            env = environment(
                CASES[0],
                work,
                {
                    "HOME": "/private",
                    "XUPON_LIVE_NTFY_TOPIC": "other",
                    "ELEVENLABS_API_KEY": "chosen",
                },
            )
            self.assertEqual(env["HOME"], temp)
            self.assertNotIn("XUPON_LIVE_NTFY_TOPIC", env)
            self.assertEqual(env["ELEVENLABS_API_KEY"], "chosen")
            self.assertEqual(
                (work / "config/tts.json").read_bytes(),
                (ROOT / "config/tts.example.json").read_bytes(),
            )

    def test_missing_key_fails_without_contact(self) -> None:
        """Given an explicitly requested paid service without its credential,
        When the runner prepares the case,
        Then it fails at setup before starting a child or contacting the provider.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("livekit.runner.subprocess.Popen") as popen,
        ):
            self.assertEqual(invoke(CASES[0]), (Outcome.configuration, "setup"))
            popen.assert_not_called()

    def test_hosted_preflight_reports_missing_configuration(self) -> None:
        """Given a hosted case with incomplete configuration,
        When the workflow checks its prerequisites,
        Then it marks the case skipped, names only missing inputs and exits successfully.
        Source: docs/engineering/live-tests.md#github-configuration
        """
        from live import main

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("livekit.runner.ROOT", Path(temp)),
            patch("sys.argv", ["live.py", "ci-preflight", "stt.google"]),
            patch.dict(
                "os.environ",
                {
                    "GITHUB_OUTPUT": str(Path(temp) / "output"),
                    "GITHUB_STEP_SUMMARY": str(Path(temp) / "job-summary"),
                    "GOOGLE_CLOUD_PROJECT": "test-project",
                    "XUPON_LIVE_GOOGLE_WIF_PROVIDER": "private-provider",
                },
                clear=True,
            ),
        ):
            self.assertEqual(main(), 0)
            self.assertEqual((Path(temp) / "output").read_text(), "ready=false\n")
            raw = next(Path(temp).rglob("summary.json")).read_text()
            case = json.loads(raw)["cases"][0]
            self.assertEqual(case["outcome"], "skipped")
            self.assertEqual(case["stage"], "ci_setup")
            self.assertEqual(case["missing"], ["XUPON_LIVE_GOOGLE_SERVICE_ACCOUNT"])
            self.assertNotIn("private-provider", raw)
            summary = (Path(temp) / "job-summary").read_text()
            self.assertIn("skipped", summary)
            self.assertIn("`XUPON_LIVE_GOOGLE_SERVICE_ACCOUNT`", summary)
            self.assertNotIn("private-provider", summary)

    def test_hosted_preflight_accepts_public_and_configured_cases(self) -> None:
        """Given a public probe or one with its own prerequisites supplied,
        When the workflow checks its prerequisites,
        Then it enables the job without writing an outcome before the probe runs.
        Source: docs/engineering/live-tests.md#github-configuration
        """
        from live import main

        for selector, inputs in (
            ("weather.open_meteo", {}),
            ("stt.elevenlabs", {"ELEVENLABS_API_KEY": "test-key"}),
            (
                "stt.google",
                {
                    "GOOGLE_CLOUD_PROJECT": "test-project",
                    "XUPON_LIVE_GOOGLE_WIF_PROVIDER": "test-provider",
                    "XUPON_LIVE_GOOGLE_SERVICE_ACCOUNT": "test-account",
                },
            ),
        ):
            with (
                self.subTest(selector=selector),
                tempfile.TemporaryDirectory() as temp,
                patch("livekit.runner.ROOT", Path(temp)),
                patch("sys.argv", ["live.py", "ci-preflight", selector]),
                patch.dict(
                    "os.environ",
                    {**inputs, "GITHUB_OUTPUT": str(Path(temp) / "output")},
                    clear=True,
                ),
            ):
                self.assertEqual(main(), 0)
                self.assertEqual((Path(temp) / "output").read_text(), "ready=true\n")
                self.assertFalse(list(Path(temp).rglob("summary.json")))

    def test_hardware_requires_a_target(self) -> None:
        """Given a microphone case with no selected input device,
        When an operator requests it,
        Then selection fails before opening any audio device.
        Source: docs/engineering/live-tests.md#hardware-contracts
        """
        with self.assertRaisesRegex(ValueError, "DEVICE"):
            validate_device("audio.microphone", "")

    def test_report_only_exports_fixed_fields(self) -> None:
        """Given an unsuccessful provider case with credentials in the environment,
        When the run writes diagnostics,
        Then it returns failure and exposes only bounded diagnostic fields.
        Source: docs/engineering/live-tests.md#github-configuration
        """
        import time

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("livekit.runner.ROOT", Path(temp)),
            patch.dict(
                "os.environ", {"ELEVENLABS_API_KEY": "secret-marker"}, clear=True
            ),
        ):
            rows = []
            record(
                rows,
                "stt.elevenlabs",
                time.monotonic(),
                Outcome.authentication,
                "probe",
                "make test-live CASE=stt.elevenlabs",
            )
            self.assertEqual(report(rows), 1)
            raw = next(Path(temp).rglob("summary.json")).read_text()
            self.assertNotIn("secret-marker", raw)
            self.assertEqual(
                set(json.loads(raw)["cases"][0]),
                {"case", "stage", "outcome", "seconds", "reproduce"},
            )

    def test_ntfy_cleanup_after_lost_receipt(self) -> None:
        """Given a test topic and a schedule request with a lost acknowledgement,
        When the live trial receives that error,
        Then it cancels the same sequence once and the failed request stays visible.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        import asyncio
        from livekit.services import notify

        case = next(case for case in CASES if case.key == "notifications.ntfy")
        with (
            patch.dict(
                "os.environ",
                {"XUPON_LIVE_NTFY_TOPIC": "xupon-live-offline-test"},
                clear=True,
            ),
            patch("xupon.adapters.notifications.ntfy.delivery.NtfyDelivery") as factory,
        ):
            client = factory.return_value
            client.schedule.side_effect = RuntimeError("lost receipt")
            with self.assertRaisesRegex(RuntimeError, "lost receipt"):
                asyncio.run(notify(case))
            client.schedule.assert_called_once()
            topic, sequence = client.schedule.call_args.args[:2]
            client.cancel.assert_called_once_with(topic, sequence)

    def test_open_meteo_retries_transient_live_failure_once(self) -> None:
        """Given a temporary connection failure or a retryable provider status,
        When the Open-Meteo probe requests a forecast,
        Then it retries once and validates the successful response.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        import asyncio
        import httpx
        from livekit.services import forecast
        from xupon.features.weather.forecast import WeatherError

        case = next(case for case in CASES if case.key == "weather.open_meteo")
        request = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast")
        rate_limit = httpx.HTTPStatusError(
            "rate limited", request=request, response=httpx.Response(429)
        )
        result = {
            "location": "Lisbon, Portugal",
            "temperature": 21,
            "temperature_unit": "°C",
            "selected_date": "2026-01-01",
            "updated_at": "2026-01-01T12:00",
        }
        for cause in (httpx.ConnectError("connection reset"), rate_limit):
            with (
                self.subTest(cause=type(cause)),
                patch(
                    "xupon.adapters.weather.open_meteo.forecast.OpenMeteo.forecast"
                ) as get,
                patch("asyncio.sleep") as pause,
            ):
                error = WeatherError("unavailable")
                error.__cause__ = cause
                get.side_effect = [error, result]
                asyncio.run(forecast(case))
                self.assertEqual(get.await_count, 2)
                pause.assert_awaited_once()

    def test_open_meteo_surfaces_unresolved_live_failure(self) -> None:
        """Given a persistent connection failure or a non-retryable bad request,
        When the Open-Meteo probe requests a forecast,
        Then the error remains visible and calls stay within the allowed attempt count.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        import asyncio
        import httpx
        from livekit.services import forecast
        from xupon.features.weather.forecast import WeatherError

        case = next(case for case in CASES if case.key == "weather.open_meteo")
        request = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast")
        bad_request = httpx.HTTPStatusError(
            "bad request", request=request, response=httpx.Response(400)
        )
        for cause, attempts in (
            (httpx.ConnectError("connection reset"), 2),
            (bad_request, 1),
        ):
            with (
                self.subTest(cause=type(cause)),
                patch(
                    "xupon.adapters.weather.open_meteo.forecast.OpenMeteo.forecast"
                ) as get,
                patch("asyncio.sleep"),
            ):
                error = WeatherError("unavailable")
                error.__cause__ = cause
                get.side_effect = error
                with self.assertRaises(WeatherError):
                    asyncio.run(forecast(case))
                self.assertEqual(get.await_count, attempts)

    def test_worker_refuses_checkout_environment(self) -> None:
        """Given a contributor's regular checkout and environment,
        When the private worker is invoked directly,
        Then it exits before loading a provider or reading the household configuration.
        Source: docs/engineering/live-tests.md#network-contracts
        """
        import asyncio
        from livekit.runner import child

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("livekit.runner.importlib.import_module") as load,
        ):
            self.assertEqual(asyncio.run(child(CASES[0])), Outcome.configuration)
            load.assert_not_called()
