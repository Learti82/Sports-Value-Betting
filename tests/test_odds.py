"""Tests for the pure odds-math core.

Every case here is a hand-worked example so the numbers can be checked by
eye, independent of the implementation.
"""

import math

import pytest

from core.odds import (
    ArbResult,
    american_to_decimal,
    detect_arbitrage,
    expected_value,
    fractional_to_decimal,
    implied_prob,
    kelly_fraction,
    remove_vig,
)

# ---------------------------------------------------------------------------
# american_to_decimal
# ---------------------------------------------------------------------------


class TestAmericanToDecimal:
    def test_positive_underdog(self) -> None:
        # +150 pays 150 profit on 100 stake -> decimal 2.50
        assert american_to_decimal(150) == pytest.approx(2.50)

    def test_positive_even(self) -> None:
        # +100 is even money -> decimal 2.00
        assert american_to_decimal(100) == pytest.approx(2.00)

    def test_negative_favorite(self) -> None:
        # -150 : stake 150 to win 100 -> decimal 1 + 100/150 = 1.6667
        assert american_to_decimal(-150) == pytest.approx(1.0 + 100 / 150)

    def test_negative_heavy_favorite(self) -> None:
        # -200 -> 1 + 100/200 = 1.50
        assert american_to_decimal(-200) == pytest.approx(1.50)

    def test_accepts_float(self) -> None:
        assert american_to_decimal(-110.0) == pytest.approx(1.0 + 100 / 110)

    def test_zero_is_invalid(self) -> None:
        with pytest.raises(ValueError):
            american_to_decimal(0)


# ---------------------------------------------------------------------------
# fractional_to_decimal
# ---------------------------------------------------------------------------


class TestFractionalToDecimal:
    def test_simple(self) -> None:
        # 5/2 -> 1 + 2.5 = 3.5
        assert fractional_to_decimal("5/2") == pytest.approx(3.5)

    def test_evens(self) -> None:
        # 1/1 -> 2.0
        assert fractional_to_decimal("1/1") == pytest.approx(2.0)

    def test_odds_on(self) -> None:
        # 1/2 -> 1.5
        assert fractional_to_decimal("1/2") == pytest.approx(1.5)

    def test_whitespace_and_hyphen(self) -> None:
        assert fractional_to_decimal(" 7-4 ") == pytest.approx(1.0 + 7 / 4)

    def test_tuple_input(self) -> None:
        assert fractional_to_decimal((5, 2)) == pytest.approx(3.5)

    def test_zero_denominator(self) -> None:
        with pytest.raises(ValueError):
            fractional_to_decimal("5/0")

    def test_garbage(self) -> None:
        with pytest.raises(ValueError):
            fractional_to_decimal("not-odds")


# ---------------------------------------------------------------------------
# implied_prob
# ---------------------------------------------------------------------------


class TestImpliedProb:
    def test_even(self) -> None:
        assert implied_prob(2.0) == pytest.approx(0.5)

    def test_favorite(self) -> None:
        assert implied_prob(1.25) == pytest.approx(0.8)

    def test_longshot(self) -> None:
        assert implied_prob(5.0) == pytest.approx(0.2)

    def test_odds_must_exceed_one(self) -> None:
        with pytest.raises(ValueError):
            implied_prob(1.0)
        with pytest.raises(ValueError):
            implied_prob(0.5)


# ---------------------------------------------------------------------------
# remove_vig
# ---------------------------------------------------------------------------


class TestRemoveVig:
    def test_symmetric_two_way(self) -> None:
        # 1.90 / 1.90 : each implied 0.5263, overround 1.0526 -> 0.50 / 0.50
        fair = remove_vig([1.90, 1.90])
        assert fair[0] == pytest.approx(0.5)
        assert fair[1] == pytest.approx(0.5)

    def test_probabilities_sum_to_one(self) -> None:
        fair = remove_vig([1.80, 2.10])
        assert sum(fair) == pytest.approx(1.0)

    def test_asymmetric_two_way(self) -> None:
        # implied: 1/1.5 = 0.6667, 1/3.0 = 0.3333, sum = 1.0 exactly (no vig)
        fair = remove_vig([1.5, 3.0])
        assert fair[0] == pytest.approx(2 / 3)
        assert fair[1] == pytest.approx(1 / 3)

    def test_three_way(self) -> None:
        # e.g. 1X2 market
        fair = remove_vig([2.5, 3.4, 3.0])
        assert sum(fair) == pytest.approx(1.0)
        assert all(0.0 < p < 1.0 for p in fair)
        # ordering preserved: shortest odds -> highest fair prob
        assert fair[0] > fair[2] > fair[1]

    def test_favorite_keeps_highest_prob(self) -> None:
        fair = remove_vig([1.20, 5.50])
        assert fair[0] > fair[1]

    def test_needs_two_outcomes(self) -> None:
        with pytest.raises(ValueError):
            remove_vig([2.0])

    def test_rejects_invalid_odds(self) -> None:
        with pytest.raises(ValueError):
            remove_vig([2.0, 1.0])


# ---------------------------------------------------------------------------
# expected_value
# ---------------------------------------------------------------------------


class TestExpectedValue:
    def test_positive_edge(self) -> None:
        # fair 0.55, offered 2.0 -> 0.55*2 - 1 = 0.10 (+10% EV)
        assert expected_value(0.55, 2.0) == pytest.approx(0.10)

    def test_fair_price_zero_ev(self) -> None:
        # fair 0.5, offered 2.0 -> exactly break-even
        assert expected_value(0.5, 2.0) == pytest.approx(0.0)

    def test_negative_edge(self) -> None:
        # fair 0.45, offered 2.0 -> -0.10
        assert expected_value(0.45, 2.0) == pytest.approx(-0.10)

    def test_rejects_bad_prob(self) -> None:
        with pytest.raises(ValueError):
            expected_value(1.2, 2.0)
        with pytest.raises(ValueError):
            expected_value(-0.1, 2.0)

    def test_rejects_bad_odds(self) -> None:
        with pytest.raises(ValueError):
            expected_value(0.5, 1.0)


# ---------------------------------------------------------------------------
# kelly_fraction
# ---------------------------------------------------------------------------


class TestKellyFraction:
    def test_zero_when_no_edge(self) -> None:
        assert kelly_fraction(0.5, 2.0) == 0.0

    def test_zero_when_negative_edge(self) -> None:
        assert kelly_fraction(0.45, 2.0) == 0.0

    def test_full_kelly_worked_example(self) -> None:
        # fair 0.55, odds 2.0: b = 1, full kelly = (b*p - q)/b = (0.55 - 0.45)/1 = 0.10
        assert kelly_fraction(0.55, 2.0, kelly_multiplier=1.0) == pytest.approx(0.10)

    def test_quarter_kelly_default(self) -> None:
        # default multiplier 0.25 -> 0.10 * 0.25 = 0.025
        assert kelly_fraction(0.55, 2.0) == pytest.approx(0.025)

    def test_kelly_equals_ev_over_b(self) -> None:
        # identity: full kelly = EV / (odds - 1)
        p, odds = 0.40, 3.0
        expected = expected_value(p, odds) / (odds - 1)
        assert kelly_fraction(p, odds, kelly_multiplier=1.0) == pytest.approx(expected)

    def test_rejects_bad_multiplier(self) -> None:
        with pytest.raises(ValueError):
            kelly_fraction(0.55, 2.0, kelly_multiplier=0.0)
        with pytest.raises(ValueError):
            kelly_fraction(0.55, 2.0, kelly_multiplier=-1.0)


# ---------------------------------------------------------------------------
# detect_arbitrage
# ---------------------------------------------------------------------------


class TestDetectArbitrage:
    def test_no_arbitrage(self) -> None:
        # 1.90 / 1.90 : inverse sum 1.0526 > 1 -> no arb
        assert detect_arbitrage({"home": 1.90, "away": 1.90}) is None

    def test_break_even_is_not_arbitrage(self) -> None:
        # 2.0 / 2.0 : inverse sum exactly 1.0 -> not < 1 -> no arb
        assert detect_arbitrage({"home": 2.0, "away": 2.0}) is None

    def test_clear_arbitrage_two_way(self) -> None:
        # 2.10 / 2.10 : inverse sum = 0.95238 < 1 -> arb
        result = detect_arbitrage({"home": 2.10, "away": 2.10})
        assert isinstance(result, ArbResult)
        # guaranteed return = 1/0.95238 - 1 = 0.05 -> 5%
        assert result.profit_pct == pytest.approx(5.0, abs=1e-3)
        # symmetric odds -> even stake split of 50/50
        assert result.stakes["home"] == pytest.approx(50.0)
        assert result.stakes["away"] == pytest.approx(50.0)

    def test_arbitrage_stakes_sum_to_total(self) -> None:
        result = detect_arbitrage({"home": 2.10, "away": 2.10}, total_stake=1000.0)
        assert result is not None
        assert sum(result.stakes.values()) == pytest.approx(1000.0)

    def test_arbitrage_locks_equal_payout(self) -> None:
        # The whole point: payout is identical regardless of which outcome wins.
        odds = {"home": 2.20, "away": 2.05}
        result = detect_arbitrage(odds, total_stake=1000.0)
        assert result is not None
        payout_home = result.stakes["home"] * odds["home"]
        payout_away = result.stakes["away"] * odds["away"]
        assert payout_home == pytest.approx(payout_away)
        # and that guaranteed payout beats the total staked
        assert payout_home > 1000.0

    def test_three_way_arbitrage(self) -> None:
        # inverse sum = 1/3.4 + 1/3.5 + 1/3.6 = 0.2941 + 0.2857 + 0.2778 = 0.8576 < 1
        odds = {"1": 3.4, "X": 3.5, "2": 3.6}
        result = detect_arbitrage(odds, total_stake=1000.0)
        assert result is not None
        assert sum(result.stakes.values()) == pytest.approx(1000.0)
        payouts = [result.stakes[k] * odds[k] for k in odds]
        assert max(payouts) == pytest.approx(min(payouts))

    def test_requires_two_outcomes(self) -> None:
        with pytest.raises(ValueError):
            detect_arbitrage({"home": 2.0})

    def test_rejects_invalid_odds(self) -> None:
        with pytest.raises(ValueError):
            detect_arbitrage({"home": 1.0, "away": 2.0})

    def test_rejects_nonpositive_total_stake(self) -> None:
        with pytest.raises(ValueError):
            detect_arbitrage({"home": 2.1, "away": 2.1}, total_stake=0.0)


# ---------------------------------------------------------------------------
# cross-function sanity: de-vig then EV should be ~0 against the sharp book itself
# ---------------------------------------------------------------------------


def test_devig_against_source_book_is_zero_ev() -> None:
    odds = [1.80, 2.10]
    fair = remove_vig(odds)
    # A no-vig fair prob priced back into the *vigged* odds is +EV to the bettor's
    # disadvantage side and advantage side; but priced into the fair decimal
    # (1/fair) it is exactly zero EV.
    for p in fair:
        fair_decimal = 1.0 / p
        assert expected_value(p, fair_decimal) == pytest.approx(0.0)


def test_math_is_finite() -> None:
    assert math.isfinite(american_to_decimal(-110))
    assert math.isfinite(fractional_to_decimal("11/4"))
