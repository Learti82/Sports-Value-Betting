"""Bet logging + automatic closing-line capture (the CLV pipeline)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app import capture_closing_lines
from core.models import Bet, Event
from db.database import Database
from db.repository import Repositories


@pytest.fixture
def repos() -> Repositories:
    return Repositories(Database(":memory:"))


def _event(repos: Repositories, commence: datetime) -> int:
    return repos.events.upsert(
        Event(
            sport="soccer", league="EPL", home="Arsenal", away="Chelsea",
            commence_time=commence,
        )
    )


class TestBetLogging:
    def test_add_persists_market_and_outcome(self, repos: Repositories) -> None:
        eid = _event(repos, datetime(2026, 8, 2, 14, 0, tzinfo=UTC))
        bid = repos.bets.add(
            Bet(event_id=eid, bookmaker="williamhill", market="moneyline",
                outcome="home", stake=10, odds_taken=2.2)
        )
        bet = repos.bets.get(bid)
        assert bet is not None
        assert bet.market == "moneyline"
        assert bet.outcome == "home"
        assert bet.closing_odds is None


class TestClosingCapture:
    def test_captures_sharp_close_after_kickoff(self, repos: Repositories) -> None:
        started = datetime.now(tz=UTC) - timedelta(hours=2)
        eid = _event(repos, started)
        # Pinnacle price drifted; the last one before kickoff is the close.
        repos.odds.insert_snapshot(
            eid, "pinnacle", "moneyline", "home", 2.00, started - timedelta(hours=2)
        )
        repos.odds.insert_snapshot(
            eid, "pinnacle", "moneyline", "home", 1.83, started - timedelta(minutes=1)
        )
        bid = repos.bets.add(
            Bet(event_id=eid, bookmaker="williamhill", market="moneyline",
                outcome="home", stake=10, odds_taken=2.20)
        )

        captured = capture_closing_lines(repos, sharp_book="pinnacle")
        assert captured == 1
        bet = repos.bets.get(bid)
        assert bet is not None
        assert bet.closing_odds == pytest.approx(1.83)  # took 2.20, beat the 1.83 close

    def test_does_not_capture_before_kickoff(self, repos: Repositories) -> None:
        future = datetime.now(tz=UTC) + timedelta(hours=2)
        eid = _event(repos, future)
        repos.odds.insert_snapshot(
            eid, "pinnacle", "moneyline", "home", 1.90, datetime.now(tz=UTC)
        )
        repos.bets.add(
            Bet(event_id=eid, bookmaker="williamhill", market="moneyline",
                outcome="home", stake=10, odds_taken=2.0)
        )
        assert capture_closing_lines(repos, sharp_book="pinnacle") == 0

    def test_idempotent_once_captured(self, repos: Repositories) -> None:
        started = datetime.now(tz=UTC) - timedelta(hours=1)
        eid = _event(repos, started)
        repos.odds.insert_snapshot(
            eid, "pinnacle", "moneyline", "home", 1.90, started - timedelta(minutes=1)
        )
        repos.bets.add(
            Bet(event_id=eid, bookmaker="williamhill", market="moneyline",
                outcome="home", stake=10, odds_taken=2.0)
        )
        assert capture_closing_lines(repos, "pinnacle") == 1
        # Already has a closing line -> not re-captured.
        assert capture_closing_lines(repos, "pinnacle") == 0
