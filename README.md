# Sports Value-Betting & Arbitrage Engine

A self-running, **100% free / open-source** sports betting *edge-detection*
engine. It does **not** place bets. It scrapes live odds, computes fair
probabilities from a sharp reference book (Pinnacle), and alerts you to:

1. **Value bets** — a soft bookmaker prices an outcome longer than its true
   probability, so expected value is positive.
2. **Arbitrage** — odds across books guarantee a profit whatever the result.

The whole edge is the methodology: de-vig Pinnacle to get a no-vig fair
probability, then measure every soft book against that fair line. Truth always
comes from the sharp book — never from a soft book.

## Stack

Python 3.11+, `uv` for dependencies. SQLite for storage, `httpx` + `selectolax`
for scraping (Playwright only where JS is unavoidable), Telegram for alerts.
No paid APIs, no accounts that cost money.

## Development

```bash
uv venv --python 3.11
uv pip install -e ".[dev]"

uv run pytest        # tests
uv run ruff check .  # lint
uv run mypy          # type-check
```

## Build status

The engine is built phase by phase.

### Phase 1 — Odds math core (`core/odds.py`) ✅

The pure, fully unit-tested mathematical core. No I/O, no config, no business
logic — every function is a function of its arguments only, so it can be tested
and reused everywhere else. Decimal odds are used internally; format conversions
happen only at the input edge.

| Function | What it does |
| --- | --- |
| `american_to_decimal(american)` | Moneyline → decimal (e.g. `+150 → 2.50`, `-200 → 1.50`). |
| `fractional_to_decimal(frac)` | Fractional → decimal (e.g. `"5/2" → 3.50`). |
| `implied_prob(decimal_odds)` | Vigged implied probability `1/odds`. |
| `remove_vig(outcome_odds)` | Strip the margin across a full market (multiplicative method) so fair probabilities sum to 1. `[1.90, 1.90] → [0.5, 0.5]`. |
| `expected_value(fair_prob, offered_odds)` | EV per unit: `fair_prob × odds − 1`. |
| `kelly_fraction(fair_prob, offered_odds, kelly_multiplier=0.25)` | Bankroll fraction to stake (quarter-Kelly default); `0` when EV ≤ 0. |
| `detect_arbitrage(best_odds_per_outcome, total_stake=100)` | Returns an `ArbResult` (guaranteed return %, stake split) when `sum(1/odds) < 1`, else `None`. |

Run the Phase 1 tests:

```bash
uv run pytest tests/test_odds.py
```
