"""Pure odds / probability / staking math.

This module is the mathematical heart of the engine and the *only* place the
edge is defined. It has three hard rules:

1. **Purely functional.** No I/O, no database, no scraping, no config lookups.
   Everything here is a function of its arguments. This is what makes it fully
   unit-testable and reusable across every other layer.
2. **Decimal odds internally.** Conversions from American / fractional happen
   at the input edge; every calculation downstream uses decimal odds.
3. **Truth comes from the sharp book.** These functions do not know which book
   is sharp — the caller de-vigs the sharp reference (Pinnacle) and feeds the
   resulting fair probabilities in. Nothing here invents "true" probability
   from a soft book.

Worked reference examples live in ``tests/test_odds.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "ArbResult",
    "american_to_decimal",
    "detect_arbitrage",
    "expected_value",
    "fractional_to_decimal",
    "implied_prob",
    "kelly_fraction",
    "remove_vig",
]


# ---------------------------------------------------------------------------
# Odds format conversions (input edge only)
# ---------------------------------------------------------------------------


def american_to_decimal(american: float) -> float:
    """Convert American (moneyline) odds to decimal odds.

    Positive lines pay ``american/100`` profit per unit staked; negative lines
    require ``|american|`` staked to win 100.

    >>> american_to_decimal(150)   # +150
    2.5
    >>> american_to_decimal(-200)  # -200
    1.5
    """
    if american == 0:
        raise ValueError("American odds cannot be zero")
    if american > 0:
        return 1.0 + american / 100.0
    return 1.0 + 100.0 / abs(american)


def fractional_to_decimal(fractional: str | tuple[float, float]) -> float:
    """Convert fractional odds (e.g. ``"5/2"`` or ``(5, 2)``) to decimal odds.

    Accepts ``/`` or ``-`` as the separator in string form and tolerates
    surrounding whitespace. ``num/den`` maps to ``1 + num/den``.

    >>> fractional_to_decimal("5/2")
    3.5
    >>> fractional_to_decimal("1/1")
    2.0
    """
    if isinstance(fractional, tuple):
        num, den = fractional
    else:
        text = fractional.strip().replace("-", "/")
        parts = text.split("/")
        if len(parts) != 2:
            raise ValueError(f"Cannot parse fractional odds: {fractional!r}")
        try:
            num, den = float(parts[0]), float(parts[1])
        except ValueError as exc:
            raise ValueError(f"Cannot parse fractional odds: {fractional!r}") from exc

    if den == 0:
        raise ValueError("Fractional odds denominator cannot be zero")
    if num < 0 or den < 0:
        raise ValueError("Fractional odds cannot be negative")
    return 1.0 + num / den


# ---------------------------------------------------------------------------
# Probabilities
# ---------------------------------------------------------------------------


def _validate_decimal_odds(odds: float) -> None:
    if odds <= 1.0:
        raise ValueError(f"Decimal odds must be > 1.0, got {odds}")


def implied_prob(decimal_odds: float) -> float:
    """Implied probability of a single decimal price: ``1 / odds``.

    This is the *vigged* probability — it includes the bookmaker's margin.
    Use :func:`remove_vig` to strip the margin across a full market.

    >>> implied_prob(2.0)
    0.5
    """
    _validate_decimal_odds(decimal_odds)
    return 1.0 / decimal_odds


def remove_vig(outcome_odds: list[float]) -> list[float]:
    """Strip the bookmaker margin from a complete market's decimal odds.

    Uses the **multiplicative (normalization) method**: take each outcome's
    implied probability, then divide by the market overround so the fair
    probabilities sum to exactly 1.0.

    Example (a balanced two-way market with vig)::

        remove_vig([1.90, 1.90]) -> [0.5, 0.5]

    ``outcome_odds`` must contain every outcome in the market (2 for a
    moneyline, 3 for a 1X2 market, etc.), otherwise the normalization is
    meaningless.
    """
    if len(outcome_odds) < 2:
        raise ValueError("A market needs at least two outcomes to de-vig")
    for odds in outcome_odds:
        _validate_decimal_odds(odds)

    implied = [implied_prob(o) for o in outcome_odds]
    overround = sum(implied)
    return [p / overround for p in implied]


# ---------------------------------------------------------------------------
# Value: expected value and staking
# ---------------------------------------------------------------------------


def _validate_prob(prob: float) -> None:
    if not 0.0 <= prob <= 1.0:
        raise ValueError(f"Probability must be in [0, 1], got {prob}")


def expected_value(fair_prob: float, offered_decimal_odds: float) -> float:
    """Expected value per unit staked.

    ``EV = fair_prob * offered_odds - 1``. Positive means the soft book is
    offering a price longer than the sharp-derived fair probability implies.

    >>> expected_value(0.55, 2.0)
    0.10000000000000009
    """
    _validate_prob(fair_prob)
    _validate_decimal_odds(offered_decimal_odds)
    return fair_prob * offered_decimal_odds - 1.0


def kelly_fraction(
    fair_prob: float,
    offered_decimal_odds: float,
    kelly_multiplier: float = 0.25,
) -> float:
    """Fraction of bankroll to stake, scaled by ``kelly_multiplier``.

    Full Kelly for a decimal-odds bet is ``(b*p - q) / b`` where
    ``b = odds - 1``, ``p = fair_prob`` and ``q = 1 - p``. This simplifies to
    ``EV / (odds - 1)``. Returns ``0`` when there is no edge (``EV <= 0``) —
    Kelly never tells you to bet a negative-EV price.

    ``kelly_multiplier`` (default 0.25 = quarter Kelly) tames variance; it must
    be positive.

    >>> round(kelly_fraction(0.55, 2.0), 4)   # quarter Kelly
    0.025
    """
    _validate_prob(fair_prob)
    _validate_decimal_odds(offered_decimal_odds)
    if kelly_multiplier <= 0.0:
        raise ValueError("kelly_multiplier must be > 0")

    ev = expected_value(fair_prob, offered_decimal_odds)
    if ev <= 0.0:
        return 0.0

    b = offered_decimal_odds - 1.0
    full_kelly = ev / b
    return full_kelly * kelly_multiplier


# ---------------------------------------------------------------------------
# Arbitrage
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArbResult:
    """A locked-profit arbitrage opportunity.

    Attributes:
        profit_pct: Guaranteed return on total stake, as a percentage.
        total_stake: The total amount split across all outcomes.
        stakes: Per-outcome stake allocation that equalizes payout.
        inverse_sum: ``sum(1/odds)`` — strictly below 1.0 for a real arb.
    """

    profit_pct: float
    total_stake: float
    stakes: dict[str, float]
    inverse_sum: float


def detect_arbitrage(
    best_odds_per_outcome: dict[str, float],
    total_stake: float = 100.0,
) -> ArbResult | None:
    """Detect a cross-book arbitrage and compute the profit-locking stakes.

    An arbitrage exists when the best available decimal price for every outcome
    satisfies ``sum(1/odds) < 1``. When it does, stake each outcome
    proportionally to its implied probability so that every outcome pays out the
    same amount — locking in profit regardless of the result.

    ``best_odds_per_outcome`` maps an outcome label to the single best decimal
    price found across all books for that outcome. Returns ``None`` when no
    arbitrage exists (including the exact break-even case ``sum == 1``).
    """
    if len(best_odds_per_outcome) < 2:
        raise ValueError("Arbitrage needs at least two outcomes")
    if total_stake <= 0.0:
        raise ValueError("total_stake must be > 0")
    for odds in best_odds_per_outcome.values():
        _validate_decimal_odds(odds)

    inverse_sum = sum(1.0 / o for o in best_odds_per_outcome.values())
    if inverse_sum >= 1.0:
        return None

    stakes = {
        outcome: total_stake * (1.0 / odds) / inverse_sum
        for outcome, odds in best_odds_per_outcome.items()
    }
    profit_pct = (1.0 / inverse_sum - 1.0) * 100.0

    return ArbResult(
        profit_pct=profit_pct,
        total_stake=total_stake,
        stakes=stakes,
        inverse_sum=inverse_sum,
    )
