"""Telegram alerts (free) via the bot HTTP API.

Message formatting is separated into pure functions so it can be unit-tested,
while :class:`TelegramNotifier` handles delivery. If no token/chat id is
configured the notifier degrades to logging only — the whole system still runs
with zero setup and zero cost.
"""

from __future__ import annotations

from typing import Any

import httpx

from config.logging import get_logger
from core.models import ScraperHealth
from engine.clv import BetSummary

_log = get_logger("alerts")


def _fmt_kickoff(iso: str) -> str:
    return iso.replace("T", " ").replace("+00:00", " UTC")


def format_value(details: dict[str, Any]) -> str:
    """Format a value-bet opportunity for Telegram."""
    return (
        "💰 <b>Value bet</b>\n"
        f"{details['home']} vs {details['away']} ({details['league']})\n"
        f"🕒 {_fmt_kickoff(details['commence_time'])}\n"
        f"Market: {details['market']} → <b>{details['outcome']}</b>\n"
        f"Book: <b>{details['book']}</b> @ {details['soft_odds']}\n"
        f"Pinnacle fair prob: {details['fair_prob'] * 100:.1f}% "
        f"(fair odds {details['fair_decimal']})\n"
        f"EV: <b>+{details['ev_pct']:.2f}%</b>\n"
        f"Suggested stake: {details['kelly_fraction'] * 100:.2f}% of bankroll "
        "(¼-Kelly)"
    )


def format_arb(details: dict[str, Any]) -> str:
    """Format an arbitrage opportunity (with stake split) for Telegram."""
    legs = "\n".join(
        f"  • {leg['outcome']}: <b>{leg['book']}</b> @ {leg['odds']} "
        f"→ stake {leg['stake_pct']}%"
        for leg in details["legs"]
    )
    return (
        "🔁 <b>Arbitrage</b>\n"
        f"{details['home']} vs {details['away']} ({details['league']})\n"
        f"🕒 {_fmt_kickoff(details['commence_time'])}\n"
        f"Market: {details['market']}\n"
        f"Guaranteed return: <b>+{details['profit_pct']:.2f}%</b>\n"
        f"{legs}"
    )


def format_health(book: str, went_down: bool) -> str:
    """Format a scraper health transition alert."""
    if went_down:
        return f"⚠️ Scraper <b>{book}</b> is down"
    return f"✅ <b>{book}</b> back online"


def format_heartbeat(
    healthy_books: int, total_books: int, opportunities_today: int
) -> str:
    """Daily 'still running' heartbeat."""
    return (
        "❤️ <b>Still running</b>\n"
        f"{healthy_books}/{total_books} books healthy\n"
        f"{opportunities_today} opportunities in the last 24h"
    )


def format_report(summary: BetSummary) -> str:
    """CLV / ROI summary for the report command."""
    return (
        "📊 <b>CLV / ROI report</b>\n"
        f"Bets: {summary.n_bets} ({summary.n_settled} settled)\n"
        f"Staked: {summary.total_staked:.2f}u | PnL: {summary.total_pnl:+.2f}u\n"
        f"ROI: <b>{summary.roi_pct:+.2f}%</b> | Win rate: {summary.win_rate_pct:.1f}%\n"
        f"CLV samples: {summary.n_with_clv} | Avg CLV: "
        f"<b>{summary.avg_clv_pct:+.2f}%</b> | Beat close: "
        f"{summary.beat_close_rate_pct:.1f}%"
    )


def format_health_overview(items: list[ScraperHealth]) -> str:
    lines = [
        f"  {'🟢' if h.status == 'healthy' else '🔴'} {h.bookmaker}"
        f" (fails: {h.consecutive_failures})"
        for h in items
    ]
    return "🩺 <b>Scraper health</b>\n" + "\n".join(lines)


class TelegramNotifier:
    """Sends messages through the Telegram bot API, or logs if unconfigured."""

    def __init__(
        self,
        bot_token: str | None,
        chat_id: str | None,
        client: httpx.AsyncClient,
    ) -> None:
        self._token = bot_token
        self._chat_id = chat_id
        self._client = client

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat_id)

    async def send(self, text: str) -> bool:
        """Send a message. Returns True if delivered, False if it no-oped/failed."""
        if not self.enabled:
            _log.info("alert_unconfigured", preview=text.splitlines()[0])
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        try:
            resp = await self._client.post(
                url,
                json={
                    "chat_id": self._chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=15.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            _log.error("alert_send_failed", error=str(exc))
            return False
        return True
