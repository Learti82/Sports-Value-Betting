"""Shared domain models used across scrapers, storage, and the engine.

These are plain dataclasses with no behaviour beyond validation of their own
fields. Keeping them here (rather than inside the DB or scraper layers) means
every layer speaks the same vocabulary without importing each other.

All datetimes are timezone-aware UTC. Odds are decimal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

# Canonical outcome labels a scraper must emit. The scraper knows which
# participant is home/away, so the rest of the system never has to guess.
OutcomeLabel = Literal["home", "away", "draw", "over", "under"]

OpportunityType = Literal["value", "arb"]
OpportunityStatus = Literal["open", "closed"]
HealthStatus = Literal["healthy", "degraded"]
BetResult = Literal["win", "loss", "push", "pending"]


def utcnow() -> datetime:
    """Timezone-aware current time in UTC (never naive)."""
    return datetime.now(tz=UTC)


@dataclass(frozen=True)
class RawOdds:
    """One price for one outcome, as emitted by a scraper.

    A scraper returns a flat list of these — one per outcome per market. The
    ``outcome`` is already canonical (see :data:`OutcomeLabel`) because the
    scraper is the only component that knows the site's home/away convention.
    """

    bookmaker: str
    sport: str
    league: str
    home_team: str
    away_team: str
    commence_time: datetime
    market: str
    outcome: str
    decimal_odds: float
    captured_at: datetime = field(default_factory=utcnow)

    def __post_init__(self) -> None:
        if self.decimal_odds <= 1.0:
            raise ValueError(f"decimal_odds must be > 1.0, got {self.decimal_odds}")
        if self.commence_time.tzinfo is None:
            raise ValueError("commence_time must be timezone-aware")


@dataclass
class Event:
    sport: str
    league: str
    home: str
    away: str
    commence_time: datetime
    id: int | None = None


@dataclass
class Opportunity:
    type: OpportunityType
    event_id: int
    details: dict[str, Any]
    ev_pct: float
    detected_at: datetime = field(default_factory=utcnow)
    status: OpportunityStatus = "open"
    id: int | None = None


@dataclass
class Bet:
    event_id: int
    bookmaker: str
    stake: float
    odds_taken: float
    market: str = "moneyline"
    outcome: str = "home"
    result: BetResult = "pending"
    closing_odds: float | None = None
    pnl: float | None = None
    id: int | None = None


@dataclass
class ScraperHealth:
    bookmaker: str
    status: HealthStatus = "healthy"
    consecutive_failures: int = 0
    last_success_at: datetime | None = None
    last_error: str | None = None
