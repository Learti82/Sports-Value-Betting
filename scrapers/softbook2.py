"""SoftBook2 — a static-HTML soft book parsed with selectolax.

Template for a book that renders odds into HTML. ``selectolax`` is used for fast
parsing (no browser). Point ``SVB_SOFTBOOK2_URL`` at the real page. The expected
markup is documented on :func:`parse_softbook_html`; the parser is pure and
unit-tested. Only reach for Playwright if a site truly requires JS — this one
does not.
"""

from __future__ import annotations

from datetime import datetime
from typing import ClassVar

from selectolax.parser import HTMLParser

from core.models import RawOdds, utcnow
from scrapers.base import BaseScraper
from scrapers.registry import register

_VALID_OUTCOMES = {"home", "away", "draw", "over", "under"}


def parse_softbook_html(
    html: str,
    book_name: str,
    sport: str,
    captured_at: datetime | None = None,
) -> list[RawOdds]:
    """Parse odds out of a static HTML page.

    Expected markup: each event is a ``.event`` element carrying
    ``data-home``, ``data-away``, ``data-league`` and ``data-start`` (ISO)
    attributes, containing ``.odd`` elements with ``data-market``,
    ``data-outcome`` and ``data-odds`` (decimal)::

        <div class="event" data-home="Arsenal" data-away="Chelsea"
             data-league="EPL" data-start="2026-08-02T14:00:00Z">
          <span class="odd" data-market="moneyline" data-outcome="home" data-odds="2.10"></span>
          ...
        </div>
    """
    captured_at = captured_at or utcnow()
    tree = HTMLParser(html)
    odds: list[RawOdds] = []

    for node in tree.css(".event"):
        home = node.attributes.get("data-home")
        away = node.attributes.get("data-away")
        start = node.attributes.get("data-start")
        if not home or not away or not start:
            continue
        commence = datetime.fromisoformat(start.replace("Z", "+00:00"))
        league = node.attributes.get("data-league") or "unknown"

        for odd in node.css(".odd"):
            market = odd.attributes.get("data-market")
            outcome = odd.attributes.get("data-outcome")
            raw_price = odd.attributes.get("data-odds")
            if not market or outcome not in _VALID_OUTCOMES or not raw_price:
                continue
            try:
                decimal_odds = float(raw_price)
            except ValueError:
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
class SoftBook2Scraper(BaseScraper):
    book_name: ClassVar[str] = "softbook2"

    async def _scrape(self) -> list[RawOdds]:
        url = self.settings.softbook2_url
        if not url:
            raise RuntimeError("softbook2_url is not configured (set SVB_SOFTBOOK2_URL)")
        captured_at = utcnow()
        all_odds: list[RawOdds] = []
        for sport in self.settings.sports:
            html = (await self._get(url, params={"sport": sport})).text
            all_odds.extend(
                parse_softbook_html(html, self.book_name, sport, captured_at)
            )
        return all_odds
