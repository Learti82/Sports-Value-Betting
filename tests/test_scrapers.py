"""Scraper tests: pure parsers + the framework's fail-safe isolation guarantee."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC

import httpx
import pytest

from config.settings import Settings
from core.models import RawOdds
from core.odds import american_to_decimal
from db.database import Database
from db.repository import HealthEvent, HealthRepository
from scrapers.base import BaseScraper
from scrapers.pinnacle import parse_pinnacle
from scrapers.softbook1 import parse_softbook_json
from scrapers.softbook2 import parse_softbook_html
from scrapers.theoddsapi import parse_the_odds_api

# ---------------------------------------------------------------------------
# Pure parsers
# ---------------------------------------------------------------------------


class TestParsePinnacle:
    def _fixture(self) -> tuple[list[dict], list[dict]]:  # type: ignore[type-arg]
        matchups = [
            {
                "id": 100,
                "type": "matchup",
                "startTime": "2026-08-02T14:00:00Z",
                "league": {"name": "EPL"},
                "participants": [
                    {"alignment": "home", "name": "Arsenal"},
                    {"alignment": "away", "name": "Chelsea"},
                ],
            },
            {  # a special with no participants -> must be skipped
                "id": 200,
                "type": "matchup",
                "startTime": "2026-08-02T14:00:00Z",
                "league": {"name": "EPL"},
                "participants": [],
            },
        ]
        markets = [
            {
                "matchupId": 100,
                "type": "moneyline",
                "period": 0,
                "prices": [
                    {"designation": "home", "price": -110},
                    {"designation": "away", "price": 120},
                    {"designation": "draw", "price": 240},
                ],
            },
            {  # not full-match / not moneyline -> skipped
                "matchupId": 100,
                "type": "spread",
                "period": 0,
                "prices": [{"designation": "home", "price": -110}],
            },
            {  # second-half moneyline -> skipped (period != 0)
                "matchupId": 100,
                "type": "moneyline",
                "period": 1,
                "prices": [{"designation": "home", "price": -110}],
            },
        ]
        return matchups, markets

    def test_parses_full_match_moneyline(self) -> None:
        matchups, markets = self._fixture()
        odds = parse_pinnacle(matchups, markets, "soccer")
        assert len(odds) == 3
        home = next(o for o in odds if o.outcome == "home")
        assert home.bookmaker == "pinnacle"
        assert home.home_team == "Arsenal"
        assert home.away_team == "Chelsea"
        assert home.league == "EPL"
        assert home.market == "moneyline"
        assert home.decimal_odds == pytest.approx(american_to_decimal(-110))
        assert home.commence_time.tzinfo is not None

    def test_skips_non_moneyline_and_specials(self) -> None:
        matchups, markets = self._fixture()
        odds = parse_pinnacle(matchups, markets, "soccer")
        # Only the 3 full-match moneyline prices survive; spread, 2nd-half and
        # the participant-less special are all dropped.
        assert len(odds) == 3
        assert all(o.market == "moneyline" for o in odds)
        assert all(o.home_team == "Arsenal" for o in odds)


class TestParseSoftbookJson:
    def test_parses_decimal_json(self) -> None:
        payload = {
            "events": [
                {
                    "home": "Arsenal",
                    "away": "Chelsea",
                    "league": "EPL",
                    "start": "2026-08-02T14:00:00Z",
                    "markets": {
                        "moneyline": {"home": 2.10, "draw": 3.40, "away": 3.60},
                    },
                }
            ]
        }
        odds = parse_softbook_json(payload, "softbook1", "soccer")
        assert len(odds) == 3
        assert {o.outcome for o in odds} == {"home", "draw", "away"}
        home = next(o for o in odds if o.outcome == "home")
        assert home.decimal_odds == pytest.approx(2.10)
        assert home.bookmaker == "softbook1"

    def test_skips_invalid_prices_and_outcomes(self) -> None:
        payload = {
            "events": [
                {
                    "home": "A",
                    "away": "B",
                    "start": "2026-08-02T14:00:00Z",
                    "markets": {
                        "moneyline": {
                            "home": 1.0,  # invalid (<= 1) -> skipped
                            "away": "not-a-number",  # skipped
                            "bogus": 2.5,  # unknown outcome -> skipped
                        }
                    },
                }
            ]
        }
        assert parse_softbook_json(payload, "softbook1", "soccer") == []


class TestParseSoftbookHtml:
    def test_parses_data_attributes(self) -> None:
        html = """
        <html><body>
          <div class="event" data-home="Arsenal" data-away="Chelsea"
               data-league="EPL" data-start="2026-08-02T14:00:00Z">
            <span class="odd" data-market="moneyline" data-outcome="home" data-odds="2.10"></span>
            <span class="odd" data-market="moneyline" data-outcome="away" data-odds="3.60"></span>
            <span class="odd" data-market="moneyline" data-outcome="bad" data-odds="9.0"></span>
          </div>
        </body></html>
        """
        odds = parse_softbook_html(html, "softbook2", "soccer")
        assert {o.outcome for o in odds} == {"home", "away"}
        home = next(o for o in odds if o.outcome == "home")
        assert home.decimal_odds == pytest.approx(2.10)
        assert home.home_team == "Arsenal"
        assert home.bookmaker == "softbook2"


class TestParseTheOddsApi:
    def _fixture(self) -> list[dict]:  # type: ignore[type-arg]
        return [
            {
                "id": "abc",
                "sport_key": "soccer_epl",
                "commence_time": "2026-08-02T14:00:00Z",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "bookmakers": [
                    {
                        "key": "pinnacle",
                        "markets": [
                            {
                                "key": "h2h",
                                "outcomes": [
                                    {"name": "Arsenal", "price": 2.10},
                                    {"name": "Chelsea", "price": 3.60},
                                    {"name": "Draw", "price": 3.40},
                                ],
                            }
                        ],
                    },
                    {
                        "key": "williamhill",
                        "markets": [
                            {
                                "key": "h2h",
                                "outcomes": [
                                    {"name": "Arsenal", "price": 2.20},
                                    {"name": "Chelsea", "price": 3.50},
                                    {"name": "Draw", "price": 3.30},
                                ],
                            },
                            {
                                "key": "totals",
                                "outcomes": [
                                    {"name": "Over", "price": 1.90, "point": 2.5},
                                    {"name": "Under", "price": 1.95, "point": 2.5},
                                ],
                            },
                            {
                                "key": "spreads",
                                "outcomes": [
                                    {"name": "Arsenal", "price": 1.95, "point": -1.5},
                                    {"name": "Chelsea", "price": 1.90, "point": 1.5},
                                ],
                            },
                        ],
                    },
                ],
            }
        ]

    def test_parses_moneyline_outcomes(self) -> None:
        odds = parse_the_odds_api(self._fixture(), "soccer")
        ml = [o for o in odds if o.market == "moneyline"]
        assert {o.outcome for o in ml} == {"home", "away", "draw"}
        pin_home = next(
            o for o in ml if o.bookmaker == "pinnacle" and o.outcome == "home"
        )
        assert pin_home.decimal_odds == pytest.approx(2.10)
        assert pin_home.sport == "soccer"

    def test_totals_are_line_aware(self) -> None:
        odds = parse_the_odds_api(self._fixture(), "soccer")
        totals = [o for o in odds if o.market.startswith("totals_")]
        assert {o.market for o in totals} == {"totals_2.5"}
        assert {o.outcome for o in totals} == {"over", "under"}
        over = next(o for o in totals if o.outcome == "over")
        assert over.decimal_odds == pytest.approx(1.90)

    def test_spreads_canonicalize_to_home_line(self) -> None:
        odds = parse_the_odds_api(self._fixture(), "soccer")
        spreads = [o for o in odds if o.market.startswith("spread_")]
        # Both sides of the -1.5 handicap share one market id.
        assert {o.market for o in spreads} == {"spread_-1.5"}
        assert {o.outcome for o in spreads} == {"home", "away"}

    def test_sharp_and_soft_both_present_for_devig(self) -> None:
        odds = parse_the_odds_api(self._fixture(), "soccer")
        home_ml = {
            o.bookmaker: o.decimal_odds
            for o in odds
            if o.market == "moneyline" and o.outcome == "home"
        }
        assert home_ml["pinnacle"] == pytest.approx(2.10)
        assert home_ml["williamhill"] == pytest.approx(2.20)


# ---------------------------------------------------------------------------
# Framework isolation: one book failing must never propagate
# ---------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    return Settings(health_failure_threshold=3, min_delay_per_book_sec=0.0, max_extra_delay_sec=0.0)


@pytest.fixture
def health() -> HealthRepository:
    return HealthRepository(Database(":memory:"))


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


class _ControllableScraper(BaseScraper):
    book_name = "softbook1"

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.should_fail = False

    async def _scrape(self) -> list[RawOdds]:
        if self.should_fail:
            raise RuntimeError("site changed shape")
        from datetime import datetime

        return [
            RawOdds(
                bookmaker=self.book_name,
                sport="soccer",
                league="EPL",
                home_team="Arsenal",
                away_team="Chelsea",
                commence_time=datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
                market="moneyline",
                outcome="home",
                decimal_odds=2.1,
            )
        ]


class TestFrameworkIsolation:
    async def test_success_returns_odds_and_marks_healthy(
        self, settings: Settings, client: httpx.AsyncClient, health: HealthRepository
    ) -> None:
        scraper = _ControllableScraper(settings, client, health)
        outcome = await scraper.fetch()
        assert outcome.ok is True
        assert len(outcome.odds) == 1
        assert health.get("softbook1").status == "healthy"

    async def test_exception_never_propagates(
        self, settings: Settings, client: httpx.AsyncClient, health: HealthRepository
    ) -> None:
        scraper = _ControllableScraper(settings, client, health)
        scraper.should_fail = True
        # No exception escapes; we get an empty, not-ok outcome.
        outcome = await scraper.fetch()
        assert outcome.ok is False
        assert outcome.odds == []

    async def test_down_and_recovery_transitions(
        self, settings: Settings, client: httpx.AsyncClient, health: HealthRepository
    ) -> None:
        scraper = _ControllableScraper(settings, client, health)
        scraper.should_fail = True
        events = [(await scraper.fetch()).health_event for _ in range(3)]
        assert events[:2] == [HealthEvent.NONE, HealthEvent.NONE]
        assert events[2] is HealthEvent.WENT_DOWN

        scraper.should_fail = False
        recovered = (await scraper.fetch()).health_event
        assert recovered is HealthEvent.RECOVERED
