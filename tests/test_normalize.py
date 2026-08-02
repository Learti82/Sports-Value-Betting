"""Normalization & matching tests — the fiddliest logic, so tested hardest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.models import RawOdds
from engine.normalize import (
    build_market_view,
    canonical_team,
    match_events,
    team_similarity,
)

UTC = UTC


class TestCanonicalTeam:
    def test_strips_club_noise(self) -> None:
        assert canonical_team("Arsenal FC") == "arsenal"
        assert canonical_team("Real Madrid CF") == "real madrid"

    def test_keeps_distinguishing_words(self) -> None:
        # "City"/"United" must survive — they separate real clubs.
        assert canonical_team("Manchester United") == "manchester united"
        assert canonical_team("Manchester City") == "manchester city"
        assert canonical_team("Manchester United") != canonical_team("Manchester City")

    def test_case_and_whitespace(self) -> None:
        assert canonical_team("  cHeLsEa  ") == "chelsea"

    def test_strips_accents(self) -> None:
        assert canonical_team("Malmö FF") == canonical_team("Malmo FF")

    def test_alias_map(self) -> None:
        aliases = {"man utd": "Manchester United"}
        assert canonical_team("Man Utd", aliases) == canonical_team("Manchester United")

    def test_all_noise_falls_back(self) -> None:
        # "City" is a noise token; don't return empty string.
        assert canonical_team("City") == "city"


class TestTeamSimilarity:
    def test_identical_after_canonical(self) -> None:
        assert team_similarity("Arsenal FC", "Arsenal") == 1.0

    def test_close_names_score_high(self) -> None:
        assert team_similarity("Manchester City", "Man City FC") > 0.85

    def test_different_teams_score_low(self) -> None:
        assert team_similarity("Arsenal", "Liverpool") < 0.5

    def test_same_city_different_club_stays_apart(self) -> None:
        # The critical case: these must NOT be treated as the same team.
        assert team_similarity("Manchester United", "Manchester City") < 0.85


def _odds(
    book: str,
    home: str,
    away: str,
    outcome: str,
    price: float,
    *,
    minutes: int = 0,
    market: str = "moneyline",
    captured_offset: int = 0,
) -> RawOdds:
    start = datetime(2026, 8, 2, 14, 0, tzinfo=UTC) + timedelta(minutes=minutes)
    return RawOdds(
        bookmaker=book,
        sport="soccer",
        league="EPL",
        home_team=home,
        away_team=away,
        commence_time=start,
        market=market,
        outcome=outcome,
        decimal_odds=price,
        captured_at=datetime(2026, 8, 2, 13, 0, tzinfo=UTC) + timedelta(minutes=captured_offset),
    )


class TestMatchEvents:
    def test_same_match_different_spellings_merges(self) -> None:
        raw = [
            _odds("pinnacle", "Arsenal", "Chelsea", "home", 1.90),
            _odds("softbook1", "Arsenal FC", "Chelsea FC", "home", 2.05),
        ]
        matched = match_events(raw, sharp_book="pinnacle", fuzzy_threshold=0.85)
        assert len(matched) == 1
        assert matched[0].books == {"pinnacle", "softbook1"}
        # canonical identity comes from the sharp book
        assert matched[0].home == "Arsenal"

    def test_different_matches_stay_separate(self) -> None:
        raw = [
            _odds("pinnacle", "Arsenal", "Chelsea", "home", 1.90),
            _odds("pinnacle", "Liverpool", "Everton", "home", 1.50),
        ]
        matched = match_events(raw, sharp_book="pinnacle")
        assert len(matched) == 2

    def test_commence_time_tolerance_respected(self) -> None:
        # 20 minutes apart, tolerance 15 min -> NOT the same event
        raw = [
            _odds("pinnacle", "Arsenal", "Chelsea", "home", 1.90, minutes=0),
            _odds("softbook1", "Arsenal", "Chelsea", "home", 2.05, minutes=20),
        ]
        matched = match_events(
            raw, sharp_book="pinnacle", commence_tolerance_sec=900
        )
        assert len(matched) == 2

    def test_within_time_tolerance_merges(self) -> None:
        raw = [
            _odds("pinnacle", "Arsenal", "Chelsea", "home", 1.90, minutes=0),
            _odds("softbook1", "Arsenal", "Chelsea", "home", 2.05, minutes=10),
        ]
        matched = match_events(
            raw, sharp_book="pinnacle", commence_tolerance_sec=900
        )
        assert len(matched) == 1


class TestBuildMarketView:
    def test_unified_view_shape(self) -> None:
        raw = [
            _odds("pinnacle", "Arsenal", "Chelsea", "home", 1.90),
            _odds("pinnacle", "Arsenal", "Chelsea", "away", 4.20),
            _odds("pinnacle", "Arsenal", "Chelsea", "draw", 3.60),
            _odds("softbook1", "Arsenal FC", "Chelsea", "home", 2.10),
        ]
        matched = match_events(raw, sharp_book="pinnacle")
        assert len(matched) == 1
        view = build_market_view(matched[0], "moneyline")
        assert view["home"] == {"pinnacle": 1.90, "softbook1": 2.10}
        assert view["away"] == {"pinnacle": 4.20}
        assert set(view.keys()) == {"home", "away", "draw"}

    def test_latest_snapshot_wins(self) -> None:
        raw = [
            _odds("softbook1", "Arsenal", "Chelsea", "home", 2.00, captured_offset=0),
            _odds("softbook1", "Arsenal", "Chelsea", "home", 2.15, captured_offset=5),
        ]
        matched = match_events(raw, sharp_book="pinnacle")
        view = build_market_view(matched[0], "moneyline")
        assert view["home"]["softbook1"] == pytest.approx(2.15)
