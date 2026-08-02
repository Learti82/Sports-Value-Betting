"""Storage tests: idempotency, the unified view, dedup, and health transitions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.models import Bet, Event, Opportunity
from db.database import Database
from db.repository import HealthEvent, Repositories


@pytest.fixture
def repos() -> Repositories:
    return Repositories(Database(":memory:"))


def _event(home: str = "Arsenal", away: str = "Chelsea") -> Event:
    return Event(
        sport="soccer",
        league="EPL",
        home=home,
        away=away,
        commence_time=datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
    )


class TestEventIdempotency:
    def test_upsert_returns_same_id(self, repos: Repositories) -> None:
        a = repos.events.upsert(_event())
        b = repos.events.upsert(_event())
        assert a == b

    def test_distinct_events_get_distinct_ids(self, repos: Repositories) -> None:
        a = repos.events.upsert(_event())
        b = repos.events.upsert(_event(home="Spurs"))
        assert a != b

    def test_upcoming_filters_past(self, repos: Repositories) -> None:
        repos.events.upsert(_event())  # 2026, in the "past" relative to cutoff below
        future = Event(
            sport="soccer",
            league="EPL",
            home="A",
            away="B",
            commence_time=datetime(2030, 1, 1, tzinfo=UTC),
        )
        repos.events.upsert(future)
        after = datetime(2027, 1, 1, tzinfo=UTC)
        upcoming = repos.events.upcoming(after=after)
        assert [e.home for e in upcoming] == ["A"]


class TestOddsSnapshots:
    def test_snapshot_write_is_idempotent(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        ts = datetime(2026, 8, 2, 13, 0, tzinfo=UTC)
        for _ in range(3):
            repos.odds.insert_snapshot(eid, "pinnacle", "moneyline", "home", 1.9, ts)
        view = repos.odds.latest_for_event(eid, "moneyline")
        assert view == {"home": {"pinnacle": 1.9}}

    def test_latest_view_takes_most_recent(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        early = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        late = datetime(2026, 8, 2, 13, 0, tzinfo=UTC)
        repos.odds.insert_snapshot(eid, "pinnacle", "moneyline", "home", 1.90, early)
        repos.odds.insert_snapshot(eid, "pinnacle", "moneyline", "home", 2.05, late)
        repos.odds.insert_snapshot(eid, "softbook1", "moneyline", "home", 2.20, late)
        view = repos.odds.latest_for_event(eid, "moneyline")
        assert view["home"]["pinnacle"] == pytest.approx(2.05)
        assert view["home"]["softbook1"] == pytest.approx(2.20)

    def test_closing_odds_is_last_price(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        t1 = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        t2 = datetime(2026, 8, 2, 13, 59, tzinfo=UTC)
        repos.odds.insert_snapshot(eid, "pinnacle", "moneyline", "home", 1.90, t1)
        repos.odds.insert_snapshot(eid, "pinnacle", "moneyline", "home", 1.83, t2)
        assert repos.odds.closing_odds(eid, "pinnacle", "moneyline", "home") == pytest.approx(
            1.83
        )


class TestOpportunityDedup:
    def test_same_signature_not_duplicated_while_open(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        opp = Opportunity(type="value", event_id=eid, details={"x": 1}, ev_pct=5.0)
        assert repos.opportunities.record(opp, "sig-1") is True
        assert repos.opportunities.record(opp, "sig-1") is False
        assert repos.opportunities.open_signatures() == {"sig-1"}

    def test_close_missing_closes_and_allows_reopen(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        opp = Opportunity(type="value", event_id=eid, details={}, ev_pct=5.0)
        repos.opportunities.record(opp, "sig-1")
        closed = repos.opportunities.close_missing(set())  # nothing still open
        assert closed == 1
        assert repos.opportunities.open_signatures() == set()
        # signature can now be recorded again (it reappeared)
        assert repos.opportunities.record(opp, "sig-1") is True

    def test_count_since(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        repos.opportunities.record(
            Opportunity(type="value", event_id=eid, details={}, ev_pct=1.0), "s1"
        )
        repos.opportunities.record(
            Opportunity(type="arb", event_id=eid, details={}, ev_pct=1.0), "s2"
        )
        since = datetime(2000, 1, 1, tzinfo=UTC)
        assert repos.opportunities.count_since(since) == 2
        assert repos.opportunities.count_since(since, opp_type="arb") == 1


class TestBets:
    def test_add_and_read(self, repos: Repositories) -> None:
        eid = repos.events.upsert(_event())
        bid = repos.bets.add(Bet(event_id=eid, bookmaker="softbook1", stake=10, odds_taken=2.1))
        repos.bets.update_settlement(bid, closing_odds=1.95, result="win", pnl=11.0)
        bets = repos.bets.all()
        assert len(bets) == 1
        assert bets[0].result == "win"
        assert bets[0].closing_odds == pytest.approx(1.95)
        assert bets[0].pnl == pytest.approx(11.0)


class TestHealthTransitions:
    def test_failures_below_threshold_stay_silent(self, repos: Repositories) -> None:
        assert repos.health.record_failure("softbook1", "boom", threshold=3) is HealthEvent.NONE
        assert repos.health.record_failure("softbook1", "boom", threshold=3) is HealthEvent.NONE

    def test_crossing_threshold_alerts_once(self, repos: Repositories) -> None:
        repos.health.record_failure("softbook1", "boom", threshold=3)
        repos.health.record_failure("softbook1", "boom", threshold=3)
        # third failure crosses the threshold -> WENT_DOWN, exactly once
        assert (
            repos.health.record_failure("softbook1", "boom", threshold=3)
            is HealthEvent.WENT_DOWN
        )
        assert (
            repos.health.record_failure("softbook1", "boom", threshold=3) is HealthEvent.NONE
        )
        assert repos.health.get("softbook1").status == "degraded"

    def test_recovery_alerts_once(self, repos: Repositories) -> None:
        for _ in range(3):
            repos.health.record_failure("softbook1", "boom", threshold=3)
        assert repos.health.record_success("softbook1") is HealthEvent.RECOVERED
        # already healthy -> no repeat alert
        assert repos.health.record_success("softbook1") is HealthEvent.NONE
        h = repos.health.get("softbook1")
        assert h.status == "healthy"
        assert h.consecutive_failures == 0
        assert h.last_success_at is not None

    def test_healthy_books_listing(self, repos: Repositories) -> None:
        repos.health.record_success("pinnacle")
        for _ in range(3):
            repos.health.record_failure("softbook1", "x", threshold=3)
        assert repos.health.healthy_books() == ["pinnacle"]

    def test_last_success_preserved_across_failure(self, repos: Repositories) -> None:
        repos.health.record_success("pinnacle")
        before = repos.health.get("pinnacle").last_success_at
        repos.health.record_failure("pinnacle", "x", threshold=3)
        after = repos.health.get("pinnacle").last_success_at
        assert before == after
        assert after is not None
        assert after.tzinfo is not None


def test_snapshot_time_series_is_kept(repos: Repositories) -> None:
    # Different captured_at values are a genuine time series, not duplicates.
    eid = repos.events.upsert(_event())
    base = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
    for i in range(5):
        repos.odds.insert_snapshot(
            eid, "pinnacle", "moneyline", "home", 1.9 + i * 0.01, base + timedelta(minutes=i)
        )
    rows = repos.db.connection.execute(
        "SELECT COUNT(*) AS c FROM odds_snapshots WHERE event_id = ?", (eid,)
    ).fetchone()
    assert int(rows["c"]) == 5
