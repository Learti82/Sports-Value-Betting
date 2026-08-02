"""The Odds API — a free, documented multi-book odds source.

Unlike the HTML/JSON soft-book templates, this points at a *documented* JSON
feed (https://the-odds-api.com), so its parser is known-correct rather than
reverse-engineered. A single request returns many bookmakers at once —
**including Pinnacle** — so the emitted `RawOdds` already carry real book names
and the engine's "de-vig Pinnacle vs each soft book" logic works unchanged.

Health is tracked under the single source name ``theoddsapi``; the individual
book names live on the odds themselves.

Free tier: 500 requests/month, one free account, no card. Each sport key is one
request per scrape, so keep ``the_odds_api_sport_keys`` short and the scrape
interval generous.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from core.models import RawOdds, utcnow
from scrapers.base import BaseScraper
from scrapers.registry import register

_BASE_URL = "https://api.the-odds-api.com/v4"


def parse_the_odds_api(
    events: list[dict[str, Any]],
    sport: str,
    captured_at: datetime | None = None,
) -> list[RawOdds]:
    """Parse a ``/v4/sports/{key}/odds`` response into ``RawOdds``.

    Reads the ``h2h`` (moneyline) market from every bookmaker in every event.
    Outcome names are mapped to canonical ``home``/``away``/``draw`` by matching
    against the event's ``home_team``/``away_team``. Assumes decimal odds
    (request with ``oddsFormat=decimal``).
    """
    captured_at = captured_at or utcnow()
    odds: list[RawOdds] = []

    for event in events:
        home = event.get("home_team")
        away = event.get("away_team")
        start = event.get("commence_time")
        if not home or not away or not start:
            continue
        commence = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
        league = event.get("sport_key", "unknown")

        for bookmaker in event.get("bookmakers", []):
            book = bookmaker.get("key")
            if not book:
                continue
            for market in bookmaker.get("markets", []):
                if market.get("key") != "h2h":
                    continue
                for outcome in market.get("outcomes", []):
                    name = outcome.get("name")
                    price = outcome.get("price")
                    if price is None or name is None:
                        continue
                    if name == home:
                        canonical = "home"
                    elif name == away:
                        canonical = "away"
                    elif str(name).lower() == "draw":
                        canonical = "draw"
                    else:
                        continue
                    try:
                        decimal_odds = float(price)
                    except (TypeError, ValueError):
                        continue
                    if decimal_odds <= 1.0:
                        continue
                    odds.append(
                        RawOdds(
                            bookmaker=book,
                            sport=sport,
                            league=league,
                            home_team=home,
                            away_team=away,
                            commence_time=commence,
                            market="moneyline",
                            outcome=canonical,
                            decimal_odds=decimal_odds,
                            captured_at=captured_at,
                        )
                    )
    return odds


@register
class TheOddsAPIScraper(BaseScraper):
    book_name: ClassVar[str] = "theoddsapi"

    async def _scrape(self) -> list[RawOdds]:
        key = self.settings.the_odds_api_key
        if not key:
            raise RuntimeError(
                "the_odds_api_key not set (SVB_THE_ODDS_API_KEY) — get a free key "
                "at https://the-odds-api.com"
            )
        captured_at = utcnow()
        all_odds: list[RawOdds] = []
        for sport_key in self.settings.the_odds_api_sport_keys:
            params = {
                "apiKey": key,
                "regions": self.settings.the_odds_api_regions,
                "markets": "h2h",
                "oddsFormat": "decimal",
            }
            resp = await self._get(f"{_BASE_URL}/sports/{sport_key}/odds", params=params)
            events = resp.json()
            sport = sport_key.split("_", 1)[0]  # "soccer_epl" -> "soccer"
            all_odds.extend(parse_the_odds_api(events, sport, captured_at))
        return all_odds
