"""Pinnacle — the sharp reference book.

Pinnacle exposes structured JSON odds through its public "guest" arcadia API,
which is far more stable than scraping rendered HTML, so we use that. Two
endpoints are combined:

* ``/sports/{id}/matchups`` — the fixtures (teams, league, kickoff)
* ``/sports/{id}/markets/straight`` — the prices (American odds per outcome)

The parsing is a pure function (:func:`parse_pinnacle`) so it can be unit-tested
against captured fixtures without touching the network.

Note: the guest API key below is the public key the site itself ships to
browsers; it is not a paid credential. If Pinnacle changes the endpoint shape,
this scraper fails safe and the health monitor alerts — exactly the intended
low-touch behaviour.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from core.models import RawOdds, utcnow
from core.odds import american_to_decimal
from scrapers.base import BaseScraper
from scrapers.registry import register

_GUEST_API_KEY = "CmX2KcMrXuFmNg6YFbmTxE0y9CIrOi0R"
_BASE_URL = "https://guest.api.arcadia.pinnacle.com/0.1"

# Pinnacle numeric sport ids for the sports we care about.
_SPORT_IDS: dict[str, int] = {
    "soccer": 29,
    "tennis": 33,
    "basketball": 4,
    "baseball": 3,
    "hockey": 19,
    "football": 15,
}

_DESIGNATION_TO_OUTCOME = {"home": "home", "away": "away", "draw": "draw"}


def parse_pinnacle(
    matchups: list[dict[str, Any]],
    markets: list[dict[str, Any]],
    sport: str,
    captured_at: datetime | None = None,
) -> list[RawOdds]:
    """Combine matchup metadata and straight-market prices into ``RawOdds``.

    Only full-match moneyline (``type == "moneyline"``, ``period == 0``) markets
    are parsed. Entries without two participants (specials, props) are skipped.
    """
    captured_at = captured_at or utcnow()

    meta: dict[int, dict[str, Any]] = {}
    for m in matchups:
        if m.get("type") not in (None, "matchup"):
            continue
        participants = m.get("participants") or []
        aligned = {p.get("alignment"): p.get("name") for p in participants}
        home, away = aligned.get("home"), aligned.get("away")
        start = m.get("startTime")
        if not home or not away or not start:
            continue
        league = (m.get("league") or {}).get("name", "unknown")
        meta[int(m["id"])] = {
            "home": home,
            "away": away,
            "league": league,
            "start": datetime.fromisoformat(start.replace("Z", "+00:00")),
        }

    odds: list[RawOdds] = []
    for market in markets:
        if market.get("type") != "moneyline" or market.get("period", 0) != 0:
            continue
        info = meta.get(int(market.get("matchupId", -1)))
        if info is None:
            continue
        for price in market.get("prices") or []:
            outcome = _DESIGNATION_TO_OUTCOME.get(price.get("designation", ""))
            american = price.get("price")
            if outcome is None or american is None:
                continue
            odds.append(
                RawOdds(
                    bookmaker=PinnacleScraper.book_name,
                    sport=sport,
                    league=info["league"],
                    home_team=info["home"],
                    away_team=info["away"],
                    commence_time=info["start"],
                    market="moneyline",
                    outcome=outcome,
                    decimal_odds=american_to_decimal(float(american)),
                    captured_at=captured_at,
                )
            )
    return odds


@register
class PinnacleScraper(BaseScraper):
    book_name: ClassVar[str] = "pinnacle"

    async def _scrape(self) -> list[RawOdds]:
        headers = {"X-API-Key": _GUEST_API_KEY, "Accept": "application/json"}
        captured_at = utcnow()
        all_odds: list[RawOdds] = []
        for sport in self.settings.sports:
            sport_id = _SPORT_IDS.get(sport.lower())
            if sport_id is None:
                continue
            matchups = (
                await self._get(
                    f"{_BASE_URL}/sports/{sport_id}/matchups", headers=headers
                )
            ).json()
            markets = (
                await self._get(
                    f"{_BASE_URL}/sports/{sport_id}/markets/straight",
                    params={"primaryOnly": "true"},
                    headers=headers,
                )
            ).json()
            all_odds.extend(parse_pinnacle(matchups, markets, sport, captured_at))
        return all_odds
