"""Integration test for the orchestrator wiring (persist → scan → alert → dedup)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app import Orchestrator
from config.settings import Settings
from core.models import RawOdds
from db.database import Database
from db.repository import Repositories

START = datetime(2026, 8, 2, 14, 0, tzinfo=UTC)


class _StubNotifier:
    """Captures sent messages instead of hitting Telegram."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    @property
    def enabled(self) -> bool:
        return True

    async def send(self, text: str) -> bool:
        self.sent.append(text)
        return True


def _odds(book: str, outcome: str, price: float) -> RawOdds:
    return RawOdds(
        bookmaker=book,
        sport="soccer",
        league="EPL",
        home_team="Arsenal",
        away_team="Chelsea",
        commence_time=START,
        market="moneyline",
        outcome=outcome,
        decimal_odds=price,
        captured_at=START,
    )


def _orchestrator() -> tuple[Orchestrator, Repositories, _StubNotifier]:
    settings = Settings()
    repos = Repositories(Database(":memory:"))
    notifier = _StubNotifier()
    orch = Orchestrator(settings, repos, scrapers=[], notifier=notifier)  # type: ignore[arg-type]
    return orch, repos, notifier


class TestOrchestratorScan:
    async def test_value_opportunity_is_stored_and_alerted(self) -> None:
        orch, repos, notifier = _orchestrator()
        # Away priced short (1.80) so the best-price set is NOT an arb — this
        # isolates a pure value bet: fair home ≈ 0.474, soft home @ 2.20 ≈ +4% EV.
        odds = [
            _odds("pinnacle", "home", 2.00),
            _odds("pinnacle", "away", 1.80),
            _odds("softbook1", "home", 2.20),
        ]
        orch._persist(odds)
        new_count = await orch.scan_and_alert(odds)
        assert new_count == 1
        assert repos.opportunities.count_since(START - timedelta(days=1)) == 1
        assert any("Value bet" in m for m in notifier.sent)

    async def test_dedup_prevents_second_alert(self) -> None:
        orch, _, notifier = _orchestrator()
        odds = [
            _odds("pinnacle", "home", 2.00),
            _odds("pinnacle", "away", 1.80),
            _odds("softbook1", "home", 2.20),
        ]
        assert await orch.scan_and_alert(odds) == 1
        # Same prices again — already open, so no new alert.
        assert await orch.scan_and_alert(odds) == 0
        assert len(notifier.sent) == 1

    async def test_persist_is_idempotent(self) -> None:
        orch, repos, _ = _orchestrator()
        odds = [_odds("pinnacle", "home", 2.00)]
        orch._persist(odds)
        orch._persist(odds)
        row = repos.db.connection.execute(
            "SELECT COUNT(*) AS c FROM odds_snapshots"
        ).fetchone()
        assert int(row["c"]) == 1


class TestAdaptiveInterval:
    def test_near_kickoff_uses_tight_interval(self) -> None:
        orch, _, _ = _orchestrator()
        soon = RawOdds(
            bookmaker="pinnacle",
            sport="soccer",
            league="EPL",
            home_team="A",
            away_team="B",
            commence_time=datetime.now(tz=UTC) + timedelta(minutes=30),
            market="moneyline",
            outcome="home",
            decimal_odds=2.0,
        )
        assert orch.next_interval_sec([soon]) == orch.settings.scrape_interval_near_sec

    def test_far_event_uses_normal_interval(self) -> None:
        orch, _, _ = _orchestrator()
        later = RawOdds(
            bookmaker="pinnacle",
            sport="soccer",
            league="EPL",
            home_team="A",
            away_team="B",
            commence_time=datetime.now(tz=UTC) + timedelta(hours=5),
            market="moneyline",
            outcome="home",
            decimal_odds=2.0,
        )
        assert orch.next_interval_sec([later]) == orch.settings.scrape_interval_normal_sec

    def test_no_events_uses_normal_interval(self) -> None:
        orch, _, _ = _orchestrator()
        assert orch.next_interval_sec([]) == orch.settings.scrape_interval_normal_sec
