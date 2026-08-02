"""Opportunity engine: turn a matched event into value & arbitrage signals.

The methodology, exactly:

* De-vig the **sharp** book (Pinnacle) across the full market to get a no-vig
  fair probability per outcome. Truth comes only from the sharp book.
* For every soft book / outcome, ``EV = fair_prob * soft_odds - 1``. Flag when
  ``EV > min_ev``.
* Independently, take the best price per outcome across *all* books and test
  for arbitrage (``sum(1/odds) < 1``).

This module is pure: it consumes a :class:`MatchedEvent` and returns typed
results with a stable ``signature`` used for deduplication. Persistence and
alerting live elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.models import OpportunityType
from core.odds import detect_arbitrage, expected_value, kelly_fraction, remove_vig
from engine.normalize import MatchedEvent, build_market_view, canonical_team, markets_in


@dataclass(frozen=True)
class ScanResult:
    """A detected opportunity, ready to store and alert.

    ``signature`` uniquely identifies the opportunity for dedup: it stays
    constant while the opportunity is unchanged, and changes when the price (or
    arb composition) moves, so a materially different price re-alerts.
    """

    type: OpportunityType
    signature: str
    ev_pct: float
    details: dict[str, Any]


def _event_key(event: MatchedEvent, aliases: dict[str, str] | None) -> str:
    return (
        f"{canonical_team(event.home, aliases)}|"
        f"{canonical_team(event.away, aliases)}|"
        f"{event.commence_time.isoformat()}"
    )


def _base_details(event: MatchedEvent, market: str) -> dict[str, Any]:
    return {
        "sport": event.sport,
        "league": event.league,
        "home": event.home,
        "away": event.away,
        "commence_time": event.commence_time.isoformat(),
        "market": market,
    }


def _fair_probs(
    view: dict[str, dict[str, float]], sharp_book: str
) -> dict[str, float] | None:
    """No-vig fair probability per outcome from the sharp book.

    Returns ``None`` unless the sharp book prices *every* outcome in the market
    — de-vigging a partial market would be meaningless.
    """
    outcomes = sorted(view.keys())
    sharp_odds: list[float] = []
    for outcome in outcomes:
        odds = view[outcome].get(sharp_book)
        if odds is None:
            return None
        sharp_odds.append(odds)
    if len(sharp_odds) < 2:
        return None
    fair = remove_vig(sharp_odds)
    return dict(zip(outcomes, fair, strict=True))


def scan_market(
    event: MatchedEvent,
    market: str,
    sharp_book: str,
    min_ev: float,
    kelly_multiplier: float,
    min_arb_profit_pct: float,
    aliases: dict[str, str] | None = None,
) -> list[ScanResult]:
    """Scan a single market for value and arbitrage."""
    view = build_market_view(event, market)
    if not view:
        return []

    results: list[ScanResult] = []
    key = _event_key(event, aliases)

    # --- Value: measure every soft book against the sharp fair line ------
    fair = _fair_probs(view, sharp_book)
    if fair is not None:
        for outcome, books in view.items():
            fair_prob = fair[outcome]
            for book, soft_odds in books.items():
                if book == sharp_book:
                    continue
                ev = expected_value(fair_prob, soft_odds)
                if ev <= min_ev:
                    continue
                kf = kelly_fraction(fair_prob, soft_odds, kelly_multiplier)
                details = _base_details(event, market) | {
                    "outcome": outcome,
                    "book": book,
                    "soft_odds": round(soft_odds, 4),
                    "sharp_book": sharp_book,
                    "fair_prob": round(fair_prob, 4),
                    "fair_decimal": round(1.0 / fair_prob, 4),
                    "ev_pct": round(ev * 100, 2),
                    "kelly_fraction": round(kf, 4),
                }
                sig = f"value|{key}|{market}|{book}|{outcome}|{round(soft_odds, 3)}"
                results.append(
                    ScanResult(type="value", signature=sig, ev_pct=ev * 100, details=details)
                )

    # --- Arbitrage: best price per outcome across all books --------------
    best: dict[str, tuple[str, float]] = {}
    for outcome, books in view.items():
        book, odds = max(books.items(), key=lambda kv: kv[1])
        best[outcome] = (book, odds)

    if len(best) >= 2:
        arb = detect_arbitrage({o: price for o, (_, price) in best.items()})
        if arb is not None and arb.profit_pct >= min_arb_profit_pct:
            legs = [
                {
                    "outcome": outcome,
                    "book": book,
                    "odds": round(price, 4),
                    "stake_pct": round(arb.stakes[outcome], 2),
                }
                for outcome, (book, price) in best.items()
            ]
            details = _base_details(event, market) | {
                "profit_pct": round(arb.profit_pct, 3),
                "legs": legs,
            }
            leg_sig = ";".join(
                f"{o}:{b}:{round(p, 3)}" for o, (b, p) in sorted(best.items())
            )
            sig = f"arb|{key}|{market}|{leg_sig}"
            results.append(
                ScanResult(
                    type="arb", signature=sig, ev_pct=arb.profit_pct, details=details
                )
            )

    return results


def scan_event(
    event: MatchedEvent,
    sharp_book: str,
    min_ev: float,
    kelly_multiplier: float,
    min_arb_profit_pct: float,
    aliases: dict[str, str] | None = None,
) -> list[ScanResult]:
    """Scan every market of an event for opportunities."""
    results: list[ScanResult] = []
    for market in sorted(markets_in(event)):
        results.extend(
            scan_market(
                event,
                market,
                sharp_book,
                min_ev,
                kelly_multiplier,
                min_arb_profit_pct,
                aliases,
            )
        )
    return results
