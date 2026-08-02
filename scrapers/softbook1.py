"""SoftBook1 — a JSON-endpoint soft book.

This is a template for the common case: a book that serves its odds as JSON.
Point ``SVB_SOFTBOOK1_URL`` at the real endpoint; the expected payload shape is
documented on :func:`parse_softbook_json`. The parser is pure and unit-tested,
so when the site changes shape you adjust one function and the health monitor
tells you when that day comes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from core.models import RawOdds, utcnow
from scrapers.base import BaseScraper
from scrapers.registry import register

_VALID_OUTCOMES = {"home", "away", "draw", "over", "under"}


def parse_softbook_json(
    payload: dict[str, Any],
    book_name: str,
    sport: str,
    captured_at: datetime | None = None,
) -> list[RawOdds]:
    """Parse a JSON payload into ``RawOdds``.

    Expected shape (decimal odds already)::

        {
          "events": [
            {
              "home": "Arsenal", "away": "Chelsea",
              "league": "EPL", "start": "2026-08-02T14:00:00Z",
              "markets": {"moneyline": {"home": 2.10, "draw": 3.40, "away": 3.60}}
            }
          ]
        }
    """
    captured_at = captured_at or utcnow()
    odds: list[RawOdds] = []
    for event in payload.get("events", []):
        home, away = event.get("home"), event.get("away")
        start = event.get("start")
        if not home or not away or not start:
            continue
        commence = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        league = event.get("league", "unknown")
        for market, book_outcomes in (event.get("markets") or {}).items():
            for outcome, price in book_outcomes.items():
                if outcome not in _VALID_OUTCOMES:
                    continue
                try:
                    decimal_odds = float(price)
                except (TypeError, ValueError):
                    continue
                if decimal_odds <= 1.0:
                    continue
                odds.append(
                    RawOdds(
                        bookmaker=book_name,
                        sport=sport,
                        league=league,
                        home_team=home,
                        away_team=away,
                        commence_time=commence,
                        market=market,
                        outcome=outcome,
                        decimal_odds=decimal_odds,
                        captured_at=captured_at,
                    )
                )
    return odds


@register
class SoftBook1Scraper(BaseScraper):
    book_name: ClassVar[str] = "softbook1"

    async def _scrape(self) -> list[RawOdds]:
        url = self.settings.softbook1_url
        if not url:
            raise RuntimeError("softbook1_url is not configured (set SVB_SOFTBOOK1_URL)")
        captured_at = utcnow()
        all_odds: list[RawOdds] = []
        for sport in self.settings.sports:
            payload = (await self._get(url, params={"sport": sport})).json()
            all_odds.extend(
                parse_softbook_json(payload, self.book_name, sport, captured_at)
            )
        return all_odds
