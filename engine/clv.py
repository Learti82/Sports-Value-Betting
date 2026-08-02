"""Closing-line value (CLV) and ROI — the honest test of whether the edge is real.

If logged bets do not, over a few hundred samples, beat Pinnacle's closing
line, there is no edge. That makes CLV a first-class feature, not an
afterthought. All functions here are pure; capturing the actual closing odds is
done by the storage/scrape layers and fed in.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.models import Bet


def settle_pnl(stake: float, odds_taken: float, result: str) -> float:
    """Profit/loss of a settled bet in stake units.

    win → ``stake * (odds - 1)``; loss → ``-stake``; push → ``0``.
    Raises for an unsettled ("pending") bet.
    """
    if odds_taken <= 1.0:
        raise ValueError("odds_taken must be > 1.0")
    if result == "win":
        return stake * (odds_taken - 1.0)
    if result == "loss":
        return -stake
    if result == "push":
        return 0.0
    raise ValueError(f"cannot settle a bet with result {result!r}")


def closing_line_value(odds_taken: float, closing_odds: float) -> float:
    """Beat-the-close metric, as a percentage.

    ``(odds_taken / closing_odds - 1) * 100``. Positive means you took a longer
    price than the market closed at — i.e. you beat the closing line. This is
    the single most predictive indicator of long-run profitability.
    """
    if odds_taken <= 1.0 or closing_odds <= 1.0:
        raise ValueError("odds must be > 1.0")
    return (odds_taken / closing_odds - 1.0) * 100.0


@dataclass(frozen=True)
class BetSummary:
    n_bets: int
    n_settled: int
    total_staked: float
    total_pnl: float
    roi_pct: float
    win_rate_pct: float
    n_with_clv: int
    avg_clv_pct: float
    beat_close_rate_pct: float


def summarize(bets: list[Bet]) -> BetSummary:
    """Aggregate ROI and CLV across logged bets.

    Uses each bet's stored ``pnl`` when present, otherwise derives it from the
    result so a summary is meaningful even before settlements are written back.
    """
    settled = [b for b in bets if b.result in ("win", "loss", "push")]
    total_staked = sum(b.stake for b in settled)
    total_pnl = sum(
        b.pnl if b.pnl is not None else settle_pnl(b.stake, b.odds_taken, b.result)
        for b in settled
    )
    roi = (total_pnl / total_staked * 100.0) if total_staked > 0 else 0.0

    decisive = [b for b in settled if b.result in ("win", "loss")]
    wins = sum(1 for b in decisive if b.result == "win")
    win_rate = (wins / len(decisive) * 100.0) if decisive else 0.0

    with_clv = [b for b in bets if b.closing_odds is not None]
    clvs = [closing_line_value(b.odds_taken, b.closing_odds) for b in with_clv if b.closing_odds]
    avg_clv = (sum(clvs) / len(clvs)) if clvs else 0.0
    beat = sum(1 for c in clvs if c > 0)
    beat_rate = (beat / len(clvs) * 100.0) if clvs else 0.0

    return BetSummary(
        n_bets=len(bets),
        n_settled=len(settled),
        total_staked=total_staked,
        total_pnl=total_pnl,
        roi_pct=roi,
        win_rate_pct=win_rate,
        n_with_clv=len(with_clv),
        avg_clv_pct=avg_clv,
        beat_close_rate_pct=beat_rate,
    )
