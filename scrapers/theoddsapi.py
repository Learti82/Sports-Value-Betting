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

from config.logging import get_logger
from core.models import RawOdds, utcnow
from scrapers.base import BaseScraper
from scrapers.registry import register

_BASE_URL = "https://api.the-odds-api.com/v4"
_log = get_logger("theoddsapi")


def _fmt_line(point: float) -> str:
    """Stable string for a handicap/total line: 2.5 -> '2.5', 2.0 -> '2'."""
    return f"{float(point):g}"


def _h2h_outcome(name: str, home: str, away: str) -> str | None:
    if name == home:
        return "home"
    if name == away:
        return "away"
    if str(name).lower() == "draw":
        return "draw"
    return None


def _parse_market(
    key: str, name: str, point: float | None, home: str, away: str
) -> tuple[str, str] | None:
    """Map a raw (market key, outcome name, point) to (market_id, outcome).

    The line is baked into the ``market_id`` so the engine only ever compares
    like-for-like across books (Over 2.5 vs Over 2.5, handicap -1.5 vs -1.5) and
    de-vigs the two sides of the *same* line together.
    """
    if key == "h2h":
        outcome = _h2h_outcome(name, home, away)
        return ("moneyline", outcome) if outcome else None
    if key == "totals" and point is not None:
        side = str(name).lower()
        if side in ("over", "under"):
            return (f"totals_{_fmt_line(point)}", side)
        return None
    if key == "spreads" and point is not None:
        outcome = _h2h_outcome(name, home, away)
        if outcome not in ("home", "away"):
            return None
        # Canonicalize the line to the home team's handicap so both sides share
        # the same market id (home -1.5 and away +1.5 -> "spread_-1.5").
        line = point if outcome == "home" else -point
        return (f"spread_{_fmt_line(line)}", outcome)
    return None


def parse_the_odds_api(
    events: list[dict[str, Any]],
    sport: str,
    captured_at: datetime | None = None,
) -> list[RawOdds]:
    """Parse a ``/v4/sports/{key}/odds`` response into ``RawOdds``.

    Handles the three markets the free feed provides:

    * ``h2h``     -> ``moneyline`` (home/away/draw)
    * ``totals``  -> ``totals_<line>`` (over/under), one market per line
    * ``spreads`` -> ``spread_<line>`` (home/away), one market per handicap

    Assumes decimal odds (request with ``oddsFormat=decimal``).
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
                key = market.get("key", "")
                for outcome in market.get("outcomes", []):
                    name = outcome.get("name")
                    price = outcome.get("price")
                    if price is None or name is None:
                        continue
                    parsed = _parse_market(key, name, outcome.get("point"), home, away)
                    if parsed is None:
                        continue
                    market_id, canonical = parsed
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
                            market=market_id,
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
                "markets": ",".join(self.settings.the_odds_api_markets),
                "oddsFormat": "decimal",
            }
            resp = await self._get(f"{_BASE_URL}/sports/{sport_key}/odds", params=params)
            remaining = resp.headers.get("x-requests-remaining")
            if remaining is not None:
                _log.info(
                    "odds_api_quota",
                    remaining=remaining,
                    used=resp.headers.get("x-requests-used"),
                    last_cost=resp.headers.get("x-requests-last"),
                )
            events = resp.json()
            sport = sport_key.split("_", 1)[0]  # "soccer_epl" -> "soccer"
            all_odds.extend(parse_the_odds_api(events, sport, captured_at))
        return all_odds
