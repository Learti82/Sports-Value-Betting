"""Opportunity-engine tests: value detection from the sharp line, and arbitrage."""

from __future__ import annotations

from datetime import UTC, datetime

from core.models import RawOdds
from engine.normalize import match_events
from engine.scan import scan_event

UTC = UTC
START = datetime(2026, 8, 2, 14, 0, tzinfo=UTC)


def _odds(
    book: str, outcome: str, price: float, home: str = "Arsenal", market: str = "moneyline"
) -> RawOdds:
    return RawOdds(
        bookmaker=book,
        sport="soccer",
        league="EPL",
        home_team=home,
        away_team="Chelsea",
        commence_time=START,
        market=market,
        outcome=outcome,
        decimal_odds=price,
        captured_at=START,
    )


def _event(raw: list[RawOdds]):  # type: ignore[no-untyped-def]
    matched = match_events(raw, sharp_book="pinnacle")
    assert len(matched) == 1
    return matched[0]


class TestValueDetection:
    def test_flags_positive_ev_soft_price(self) -> None:
        # Pinnacle 2.00/2.00 -> fair 0.5 each. Soft home @ 2.20 -> EV = 0.10 (+10%).
        event = _event(
            [
                _odds("pinnacle", "home", 2.00),
                _odds("pinnacle", "away", 2.00),
                _odds("softbook1", "home", 2.20),
            ]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        values = [r for r in results if r.type == "value"]
        assert len(values) == 1
        v = values[0]
        assert v.details["book"] == "softbook1"
        assert v.details["outcome"] == "home"
        assert v.ev_pct > 9.0
        assert v.details["kelly_fraction"] > 0.0

    def test_ignores_soft_price_below_threshold(self) -> None:
        # Soft home @ 2.02 -> EV = 0.01 (1%), below the 2% threshold.
        event = _event(
            [
                _odds("pinnacle", "home", 2.00),
                _odds("pinnacle", "away", 2.00),
                _odds("softbook1", "home", 2.02),
            ]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        assert [r for r in results if r.type == "value"] == []

    def test_never_flags_the_sharp_book_against_itself(self) -> None:
        event = _event([_odds("pinnacle", "home", 2.00), _odds("pinnacle", "away", 2.00)])
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.0, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        assert [r for r in results if r.type == "value"] == []

    def test_value_on_totals_market_is_line_aware(self) -> None:
        # Over/Under 2.5: Pinnacle 2.00/2.00 -> fair 0.5. Soft over @ 2.20 -> +10% EV.
        # A different line (totals_3.5) must NOT be mixed in.
        event = _event(
            [
                _odds("pinnacle", "over", 2.00, market="totals_2.5"),
                _odds("pinnacle", "under", 2.00, market="totals_2.5"),
                _odds("softbook1", "over", 2.20, market="totals_2.5"),
                _odds("softbook1", "over", 1.50, market="totals_3.5"),  # other line
            ]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        values = [r for r in results if r.type == "value"]
        assert len(values) == 1
        assert values[0].details["market"] == "totals_2.5"
        assert values[0].details["outcome"] == "over"

    def test_no_value_without_sharp_coverage(self) -> None:
        # No Pinnacle prices at all -> cannot derive truth -> no value flagged.
        event = _event(
            [_odds("softbook1", "home", 2.20), _odds("softbook1", "away", 2.20)]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.0, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        assert [r for r in results if r.type == "value"] == []


class TestArbitrage:
    def test_detects_cross_book_arb(self) -> None:
        # home 2.10 @ softbook1, away 2.10 @ softbook2 -> inverse sum 0.952 -> ~5%
        event = _event(
            [
                _odds("pinnacle", "home", 1.95),
                _odds("pinnacle", "away", 1.95),
                _odds("softbook1", "home", 2.10),
                _odds("softbook2", "away", 2.10),
            ]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        arbs = [r for r in results if r.type == "arb"]
        assert len(arbs) == 1
        arb = arbs[0]
        assert arb.ev_pct > 4.0
        legs = {leg["outcome"]: leg for leg in arb.details["legs"]}
        assert legs["home"]["book"] == "softbook1"
        assert legs["away"]["book"] == "softbook2"

    def test_no_arb_when_prices_too_short(self) -> None:
        event = _event(
            [
                _odds("pinnacle", "home", 1.90),
                _odds("pinnacle", "away", 1.90),
                _odds("softbook1", "home", 1.95),
                _odds("softbook2", "away", 1.95),
            ]
        )
        results = scan_event(
            event, sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25,
            min_arb_profit_pct=0.5,
        )
        assert [r for r in results if r.type == "arb"] == []


class TestDedupSignature:
    def test_signature_stable_for_same_price(self) -> None:
        event = _event(
            [
                _odds("pinnacle", "home", 2.00),
                _odds("pinnacle", "away", 2.00),
                _odds("softbook1", "home", 2.20),
            ]
        )
        kwargs = dict(
            sharp_book="pinnacle", min_ev=0.02, kelly_multiplier=0.25, min_arb_profit_pct=0.5
        )
        a = scan_event(event, **kwargs)  # type: ignore[arg-type]
        b = scan_event(event, **kwargs)  # type: ignore[arg-type]
        assert {r.signature for r in a} == {r.signature for r in b}
