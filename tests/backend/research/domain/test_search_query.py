"""Verify public query constraints and calendar boundaries without network access."""

from datetime import date, datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from xupon.bootstrap.regional import load_settings
from xupon.features.research.query import prepare_search


class SearchQueryTests(TestCase):
    def test_relative_day_uses_configured_timezone_across_utc_midnight(self) -> None:
        """Given Saturday evening in São Paulo and Sunday in UTC,
        When a query asks about tomorrow,
        Then search and writing evidence refer to local Sunday.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        instant = datetime(2026, 11, 29, 1, tzinfo=timezone.utc)
        settings = load_settings(env={"XUPON_TIMEZONE": "America/Sao_Paulo"})
        with (
            patch("xupon.features.research.query.regional", return_value=settings),
            patch("xupon.features.research.query.datetime") as clock,
        ):
            clock.now.side_effect = instant.astimezone
            query = prepare_search({"consulta": "Linha 15-Prata Metrô amanhã"})

        self.assertEqual(query.text, "Linha 15-Prata Metrô 2026-11-29")
        self.assertEqual(
            query.dates, {"amanhã": {"date": "2026-11-29", "weekday": "Sunday"}}
        )

    def test_terms_keep_names_versions_and_the_period_requested(self) -> None:
        """Given a public name containing a relative word and an exact version,
        When the request also includes a relative year and incidental discussion,
        Then only the relevant query constraints are sent and the name stays literal.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        query = prepare_search(
            {
                "consulta": "arquivo podcast today hoje em dia 3.11.2",
                "termos_exatos": ["Today", "Hoje em Dia", "3.11", "3.11.2"],
                "datas_relativas": ["ano que vem"],
            },
            utterance="Hoje falamos sobre o podcast Today e o arquivo Hoje em Dia das versões 3.11 e 3.11.2 ano que vem.",
            today=date(2026, 11, 28),
        )

        self.assertEqual(
            query.text, "3.11 2027 arquivo podcast Today Hoje em Dia 3.11.2"
        )
        self.assertEqual(query.dates, {"ano que vem": {"year": "2027"}})

    def test_english_periods_use_calendar_boundaries(self) -> None:
        """Given New Year's Day and English search constraints,
        When the query refers to a past week and month, and a future day,
        Then search and writing evidence carry the corresponding calendar dates.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        query = prepare_search(
            {"consulta": "last week, last month, in 2 days https://example.test/today"},
            today=date(2026, 1, 1),
        )

        self.assertEqual(
            query.text,
            "2025-12-22 2025-12-28, 2025-12, 2026-01-03 https://example.test/today",
        )
        self.assertEqual(
            query.dates,
            {
                "last week": {"start": "2025-12-22", "end": "2025-12-28"},
                "last month": {"month": "2025-12"},
                "in 2 days": {"date": "2026-01-03", "weekday": "Saturday"},
            },
        )
