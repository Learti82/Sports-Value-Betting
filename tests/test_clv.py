"""CLV / ROI tests — the honest test of whether the edge is real."""

from __future__ import annotations

import pytest

from core.models import Bet
from engine.clv import closing_line_value, settle_pnl, summarize


class TestSettlePnl:
    def test_win(self) -> None:
        # stake 10 @ 2.5 -> profit 15
        assert settle_pnl(10, 2.5, "win") == pytest.approx(15.0)

    def test_loss(self) -> None:
        assert settle_pnl(10, 2.5, "loss") == pytest.approx(-10.0)

    def test_push(self) -> None:
        assert settle_pnl(10, 2.5, "push") == pytest.approx(0.0)

    def test_pending_raises(self) -> None:
        with pytest.raises(ValueError):
            settle_pnl(10, 2.5, "pending")

    def test_bad_odds(self) -> None:
        with pytest.raises(ValueError):
            settle_pnl(10, 1.0, "win")


class TestClosingLineValue:
    def test_beat_the_close(self) -> None:
        # took 2.10, closed 2.00 -> +5% CLV
        assert closing_line_value(2.10, 2.00) == pytest.approx(5.0)

    def test_worse_than_close(self) -> None:
        assert closing_line_value(1.90, 2.00) == pytest.approx(-5.0)

    def test_equal(self) -> None:
        assert closing_line_value(2.0, 2.0) == pytest.approx(0.0)

    def test_bad_odds(self) -> None:
        with pytest.raises(ValueError):
            closing_line_value(1.0, 2.0)


class TestSummarize:
    def test_empty(self) -> None:
        s = summarize([])
        assert s.n_bets == 0
        assert s.roi_pct == 0.0
        assert s.avg_clv_pct == 0.0

    def test_roi_and_winrate(self) -> None:
        bets = [
            Bet(event_id=1, bookmaker="b", stake=10, odds_taken=2.0, result="win", pnl=10.0),
            Bet(event_id=2, bookmaker="b", stake=10, odds_taken=2.0, result="loss", pnl=-10.0),
        ]
        s = summarize(bets)
        assert s.n_settled == 2
        assert s.total_staked == pytest.approx(20.0)
        assert s.total_pnl == pytest.approx(0.0)
        assert s.roi_pct == pytest.approx(0.0)
        assert s.win_rate_pct == pytest.approx(50.0)

    def test_derives_pnl_when_missing(self) -> None:
        # pnl not stored -> summarize derives it from the result
        bets = [Bet(event_id=1, bookmaker="b", stake=10, odds_taken=2.5, result="win")]
        s = summarize(bets)
        assert s.total_pnl == pytest.approx(15.0)
        assert s.roi_pct == pytest.approx(150.0)

    def test_clv_aggregation(self) -> None:
        bets = [
            Bet(event_id=1, bookmaker="b", stake=10, odds_taken=2.10, result="win",
                closing_odds=2.00),
            Bet(event_id=2, bookmaker="b", stake=10, odds_taken=1.90, result="loss",
                closing_odds=2.00),
            Bet(event_id=3, bookmaker="b", stake=10, odds_taken=2.00, result="pending"),
        ]
        s = summarize(bets)
        assert s.n_with_clv == 2  # the pending bet has no closing odds
        # +5% and -5% -> avg 0
        assert s.avg_clv_pct == pytest.approx(0.0)
        assert s.beat_close_rate_pct == pytest.approx(50.0)

    def test_pending_excluded_from_settled(self) -> None:
        bets = [Bet(event_id=1, bookmaker="b", stake=10, odds_taken=2.0, result="pending")]
        s = summarize(bets)
        assert s.n_bets == 1
        assert s.n_settled == 0
        assert s.total_staked == 0.0
