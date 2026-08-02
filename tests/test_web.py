"""Dashboard tests: demo fallback, live DB rendering, and JSON endpoints."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from config.settings import Settings
from core.models import Bet, Event, Opportunity
from db.database import Database
from db.repository import Repositories
from web.dashboard import create_app, load_dashboard


def _client(db_path: str) -> TestClient:
    return TestClient(create_app(Settings(database_path=db_path)))


class TestDemoFallback:
    def test_missing_db_serves_demo(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        client = _client(str(tmp_path / "does-not-exist.db"))
        resp = client.get("/")
        assert resp.status_code == 200
        assert "demo data" in resp.text
        assert "VALUE" in resp.text  # a demo value card rendered

    def test_api_reports_demo_flag(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        client = _client(str(tmp_path / "none.db"))
        body = client.get("/api/opportunities").json()
        assert body["is_demo"] is True
        assert len(body["value"]) >= 1


class TestLiveDb:
    def _seed(self, path: str) -> None:
        repos = Repositories(Database(path))
        eid = repos.events.upsert(
            Event(
                sport="soccer", league="EPL", home="Arsenal", away="Chelsea",
                commence_time=datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
            )
        )
        repos.opportunities.record(
            Opportunity(
                type="value", event_id=eid, ev_pct=4.26,
                details={
                    "sport": "soccer", "league": "EPL", "home": "Arsenal",
                    "away": "Chelsea", "commence_time": "2026-08-02T14:00:00+00:00",
                    "market": "moneyline", "outcome": "home", "book": "softbook1",
                    "soft_odds": 2.20, "sharp_book": "pinnacle", "fair_prob": 0.4739,
                    "fair_decimal": 2.11, "ev_pct": 4.26, "kelly_fraction": 0.0104,
                },
            ),
            "sig-live-1",
        )
        repos.health.record_success("pinnacle")
        repos.bets.add(
            Bet(event_id=eid, bookmaker="softbook1", stake=10, odds_taken=2.2,
                result="win", pnl=12.0, closing_odds=2.05)
        )
        repos.db.close()

    def test_renders_stored_opportunity(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        path = str(tmp_path / "live.db")
        self._seed(path)
        data = load_dashboard(Settings(database_path=path))
        assert data.is_demo is False
        assert len(data.value_opps) == 1
        assert data.value_opps[0]["book"] == "softbook1"

        resp = _client(path).get("/")
        assert resp.status_code == 200
        assert "demo data" not in resp.text
        assert "Arsenal" in resp.text

    def test_report_endpoint(self, tmp_path) -> None:  # type: ignore[no-untyped-def]
        path = str(tmp_path / "live2.db")
        self._seed(path)
        body = _client(path).get("/api/report").json()
        assert body["is_demo"] is False
        assert body["n_bets"] == 1
        assert body["n_with_clv"] == 1


def test_healthz(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert _client(str(tmp_path / "x.db")).get("/healthz").json() == {"ok": True}
