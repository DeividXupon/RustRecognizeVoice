"""Verify holiday source substitution, legacy SQLite rows and BrasilAPI normalization."""

import json
from pathlib import Path
import tempfile
import time
import unittest
import httpx
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.holidays import Holiday, HolidaySourceUnavailable
from xupon.features.calendar.service import CalendarService
from xupon.features.calendar.sqlite_store import CalendarStore
from tests.support.household import preferences


class FixtureHolidays:
    name = "Fixture"
    region = "BR"

    def __init__(self) -> None:
        self.calls: list[int] = []

    async def fetch(self, year: int) -> list[Holiday]:
        self.calls.append(year)
        return [{"date": f"{year}-05-01", "name": "Fixture holiday"}]


class HolidaySourcesTests(unittest.IsolatedAsyncioTestCase):
    async def test_cached_legacy_rows_survive_upgrade_and_are_isolated_from_replacement(
        self,
    ) -> None:
        """Given a regional holiday provider,
        When legacy cache rows are opened after a provider change,
        Then existing holidays survive migration and stay isolated by source.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_holiday_sources.py#L29-L48
        """

        def unused(request: httpx.Request) -> httpx.Response:
            self.fail(
                f"An unexpired legacy record triggered a request to {request.url.host}"
            )

        with tempfile.TemporaryDirectory() as temp, preferences(holiday_region="BR"):
            store = CalendarStore(Path(temp) / "calendar.sqlite3")
            row = {"date": "2026-05-01", "name": "Legacy holiday"}
            with store.connect() as conn:
                conn.execute(
                    "INSERT INTO holidays(year, fetched_at, payload) VALUES (?, ?, ?)",
                    (2026, time.time(), json.dumps([row])),
                )
                conn.commit()
            legacy = CalendarService(store, BrasilAPI(httpx.MockTransport(unused)))
            self.assertEqual(await legacy.holidays(2026), ([row], ""))
            source = FixtureHolidays()
            calendar = CalendarService(store, source)
            result = await calendar.execute({"acao": "consultar", "data": "2026-05-01"})
            self.assertEqual(result["holiday_source"], "Fixture")
            self.assertEqual(
                result["holidays"], [{"date": "2026-05-01", "name": "Fixture holiday"}]
            )
            self.assertEqual(await calendar.holidays(2026), (result["holidays"], ""))
            self.assertEqual(source.calls, [2026])

    async def test_brasilapi_ignores_extra_fields_and_rejects_invalid_rows(
        self,
    ) -> None:
        """Given a regional holiday provider,
        When BrasilAPI returns extra fields or malformed entries,
        Then extensions are ignored and invalid rows are rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_holiday_sources.py#L50-L62
        """

        def adapter(payload: object) -> BrasilAPI:
            return BrasilAPI(
                httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
            )

        data = [
            {"date": "2026-12-25", "name": " Holiday ", "type": "national"},
            {"date": "2026-01-01", "name": "New Year"},
        ]
        self.assertEqual(
            await adapter(data).fetch(2026),
            [
                {"date": "2026-01-01", "name": "New Year"},
                {"date": "2026-12-25", "name": "Holiday"},
            ],
        )
        for invalid in (
            {"holidays": []},
            [4],
            [{"date": "2025-01-01", "name": "Other year"}],
            [{"date": "2026-01-01", "name": ""}],
        ):
            with (
                self.subTest(payload=invalid),
                self.assertRaises(HolidaySourceUnavailable),
            ):
                await adapter(invalid).fetch(2026)
