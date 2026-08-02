"""Self-running entry point.

``python -m app watch``   run forever: scrape → persist → scan → alert → sleep.
``python -m app report``  print a CLV / ROI summary from the bets table.
``python -m app health``  print current scraper health.

The watch loop tightens its cadence near kickoff, sends a daily heartbeat, and —
because every scraper is isolated by :mod:`scrapers.base` — survives any single
book breaking. Ctrl-C shuts it down cleanly.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from datetime import timedelta

import httpx

from alerts.telegram import (
    TelegramNotifier,
    format_arb,
    format_health,
    format_heartbeat,
    format_value,
)
from config.logging import configure_logging, get_logger
from config.settings import Settings, get_settings
from core.models import Bet, Event, Opportunity, RawOdds, utcnow
from db.database import Database
from db.repository import HealthEvent, Repositories
from engine.clv import closing_line_value, settle_pnl, summarize
from engine.normalize import match_events
from engine.scan import ScanResult, scan_event
from scrapers.base import BaseScraper
from scrapers.registry import available

_log = get_logger("app")


def build_scrapers(
    settings: Settings, client: httpx.AsyncClient, repos: Repositories
) -> list[BaseScraper]:
    """Instantiate the configured books from the registry (drop-in discovery)."""
    registry = available()
    scrapers: list[BaseScraper] = []
    for book in settings.books:
        cls = registry.get(book)
        if cls is None:
            _log.warning("unknown_book", book=book)
            continue
        scrapers.append(cls(settings, client, repos.health))
    return scrapers


class Orchestrator:
    """Wires scrapers, storage, engine and alerts into one run loop."""

    def __init__(
        self,
        settings: Settings,
        repos: Repositories,
        scrapers: list[BaseScraper],
        notifier: TelegramNotifier,
    ) -> None:
        self.settings = settings
        self.repos = repos
        self.scrapers = scrapers
        self.notifier = notifier
        self._last_heartbeat = utcnow()

    # -- scraping ---------------------------------------------------------
    async def scrape_all(self) -> list[RawOdds]:
        """Scrape every book concurrently; failures are isolated per book."""
        outcomes = await asyncio.gather(*(s.fetch() for s in self.scrapers))
        all_odds: list[RawOdds] = []
        for outcome in outcomes:
            all_odds.extend(outcome.odds)
            if outcome.health_event is HealthEvent.WENT_DOWN:
                await self.notifier.send(format_health(outcome.book, went_down=True))
            elif outcome.health_event is HealthEvent.RECOVERED:
                await self.notifier.send(format_health(outcome.book, went_down=False))
        self._persist(all_odds)
        return all_odds

    def _persist(self, odds: list[RawOdds]) -> None:
        for o in odds:
            event_id = self.repos.events.upsert(
                Event(
                    sport=o.sport,
                    league=o.league,
                    home=o.home_team,
                    away=o.away_team,
                    commence_time=o.commence_time,
                )
            )
            self.repos.odds.insert_snapshot(
                event_id, o.bookmaker, o.market, o.outcome, o.decimal_odds, o.captured_at
            )

    # -- scanning + alerting ---------------------------------------------
    async def scan_and_alert(self, odds: list[RawOdds]) -> int:
        matched = match_events(
            odds,
            sharp_book=self.settings.sharp_book,
            fuzzy_threshold=self.settings.fuzzy_match_threshold,
            commence_tolerance_sec=self.settings.commence_time_tolerance_sec,
            aliases=self.settings.team_aliases,
        )
        current_signatures: set[str] = set()
        new_count = 0
        for event in matched:
            results = scan_event(
                event,
                sharp_book=self.settings.sharp_book,
                min_ev=self.settings.min_ev,
                kelly_multiplier=self.settings.kelly_multiplier,
                min_arb_profit_pct=self.settings.min_arb_profit_pct,
                aliases=self.settings.team_aliases,
            )
            if not results:
                continue
            representative = next(
                (o for o in event.odds if o.bookmaker == self.settings.sharp_book),
                event.odds[0],
            )
            event_id = self.repos.events.upsert(
                Event(
                    sport=representative.sport,
                    league=representative.league,
                    home=representative.home_team,
                    away=representative.away_team,
                    commence_time=representative.commence_time,
                )
            )
            for result in results:
                current_signatures.add(result.signature)
                opp = Opportunity(
                    type=result.type,
                    event_id=event_id,
                    details=result.details,
                    ev_pct=result.ev_pct,
                )
                if self.repos.opportunities.record(opp, result.signature):
                    new_count += 1
                    await self._alert_opportunity(result)
        self.repos.opportunities.close_missing(current_signatures)
        return new_count

    async def _alert_opportunity(self, result: ScanResult) -> None:
        text = format_value(result.details) if result.type == "value" else format_arb(
            result.details
        )
        await self.notifier.send(text)

    # -- one full cycle ---------------------------------------------------
    async def cycle(self) -> list[RawOdds]:
        odds = await self.scrape_all()
        new_opps = await self.scan_and_alert(odds)
        captured = capture_closing_lines(self.repos, self.settings.sharp_book)
        _log.info(
            "cycle_done",
            n_odds=len(odds),
            new_opportunities=new_opps,
            closing_lines_captured=captured,
        )
        await self._maybe_heartbeat()
        return odds

    async def _maybe_heartbeat(self) -> None:
        now = utcnow()
        if (now - self._last_heartbeat).total_seconds() < self.settings.heartbeat_interval_sec:
            return
        self._last_heartbeat = now
        healthy = self.repos.health.healthy_books()
        opps_today = self.repos.opportunities.count_since(now - timedelta(days=1))
        await self.notifier.send(
            format_heartbeat(len(healthy), len(self.scrapers), opps_today)
        )

    # -- adaptive interval ------------------------------------------------
    def next_interval_sec(self, odds: list[RawOdds]) -> float:
        now = utcnow()
        upcoming = [o.commence_time for o in odds if o.commence_time > now]
        if not upcoming:
            return float(self.settings.scrape_interval_normal_sec)
        secs_to_nearest = (min(upcoming) - now).total_seconds()
        if secs_to_nearest <= self.settings.near_kickoff_window_sec:
            return float(self.settings.scrape_interval_near_sec)
        return float(self.settings.scrape_interval_normal_sec)

    # -- the forever loop -------------------------------------------------
    async def watch(self) -> None:
        stop = asyncio.Event()
        _install_signal_handlers(stop)
        _log.info("watch_start", books=[s.book_name for s in self.scrapers])
        while not stop.is_set():
            try:
                odds = await self.cycle()
            except Exception as exc:  # noqa: BLE001 — the loop must never die
                _log.error("cycle_error", error=str(exc), error_type=type(exc).__name__)
                odds = []
            interval = self.next_interval_sec(odds)
            _log.info("sleeping", seconds=interval)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval)
        _log.info("watch_stopped")


def _install_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Signal handlers are unavailable on some platforms/threads.
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)


def capture_closing_lines(repos: Repositories, sharp_book: str) -> int:
    """Fill in the sharp book's closing odds for started, not-yet-captured bets.

    Runs each watch cycle (and on ``bet settle``). A bet's "close" is the last
    sharp-book price for its (event, market, outcome) recorded before kickoff,
    which the snapshot history already holds.
    """
    now = utcnow()
    captured = 0
    for bet in repos.bets.pending_without_closing():
        event = repos.events.get(bet.event_id)
        if event is None or event.id is None or event.commence_time > now:
            continue  # not started yet — the closing line isn't final
        closing = repos.odds.closing_odds(event.id, sharp_book, bet.market, bet.outcome)
        if closing is not None and bet.id is not None:
            repos.bets.set_closing_odds(bet.id, closing)
            captured += 1
    return captured


async def _run_watch(settings: Settings) -> None:
    db = Database(settings.database_path)
    repos = Repositories(db)
    async with httpx.AsyncClient(follow_redirects=True) as client:
        notifier = TelegramNotifier(
            settings.telegram_bot_token, settings.telegram_chat_id, client
        )
        scrapers = build_scrapers(settings, client, repos)
        if not scrapers:
            _log.error("no_scrapers_configured")
            return
        orchestrator = Orchestrator(settings, repos, scrapers, notifier)
        await orchestrator.watch()
    db.close()


def _run_report(settings: Settings) -> None:
    db = Database(settings.database_path)
    repos = Repositories(db)
    summary = summarize(repos.bets.all())
    print("=== CLV / ROI report ===")
    print(f"Bets logged      : {summary.n_bets} ({summary.n_settled} settled)")
    print(f"Total staked     : {summary.total_staked:.2f} units")
    print(f"Total PnL        : {summary.total_pnl:+.2f} units")
    print(f"ROI              : {summary.roi_pct:+.2f}%")
    print(f"Win rate         : {summary.win_rate_pct:.1f}%")
    print(f"CLV samples      : {summary.n_with_clv}")
    print(f"Average CLV      : {summary.avg_clv_pct:+.2f}%")
    print(f"Beat closing line: {summary.beat_close_rate_pct:.1f}% of bets")
    db.close()


def _run_health(settings: Settings) -> None:
    db = Database(settings.database_path)
    repos = Repositories(db)
    print("=== Scraper health ===")
    for h in repos.health.all():
        mark = "OK " if h.status == "healthy" else "DOWN"
        last = h.last_success_at.isoformat() if h.last_success_at else "never"
        print(f"[{mark}] {h.bookmaker:12s} fails={h.consecutive_failures} last_ok={last}")
    db.close()


def _run_quota(settings: Settings) -> None:
    """Show remaining The Odds API credits. This check itself costs 0 credits."""
    key = settings.the_odds_api_key
    if not key:
        print("No SVB_THE_ODDS_API_KEY set in .env — nothing to check.")
        return
    try:
        resp = httpx.get(
            "https://api.the-odds-api.com/v4/sports/",
            params={"apiKey": key},
            timeout=20.0,
        )
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"Could not reach The Odds API: {exc}")
        return
    remaining = resp.headers.get("x-requests-remaining", "?")
    used = resp.headers.get("x-requests-used", "?")
    print("=== The Odds API quota (current billing month) ===")
    print(f"Remaining : {remaining}")
    print(f"Used      : {used}")
    print("(The /sports endpoint used for this check is free — 0 credits.)")


def _run_serve(settings: Settings, host: str, port: int) -> None:
    """Run the read-only web dashboard locally (needs the [web] extra)."""
    try:
        import uvicorn
    except ImportError:
        _log.error("serve_needs_web_extra", hint="uv pip install -e '.[web]'")
        return
    uvicorn.run("web.dashboard:app", host=host, port=port, log_level=settings.log_level.lower())


def _run_events(settings: Settings) -> None:
    """List upcoming events with their ids (needed to log a bet)."""
    db = Database(settings.database_path)
    repos = Repositories(db)
    events = repos.events.upcoming()
    print("=== Upcoming events ===")
    if not events:
        print("(none yet — run `app watch` first to populate)")
    for e in events:
        kickoff = e.commence_time.isoformat().replace("+00:00", "Z")
        print(f"#{e.id:<5} {kickoff}  {e.home} vs {e.away}  ({e.league})")
    db.close()


def _run_bet_add(settings: Settings, args: argparse.Namespace) -> None:
    db = Database(settings.database_path)
    repos = Repositories(db)
    event = repos.events.get(args.event_id)
    if event is None:
        print(f"No event with id {args.event_id}. Run `app events` to list ids.")
        db.close()
        return
    bet = Bet(
        event_id=args.event_id,
        bookmaker=args.book,
        market=args.market,
        outcome=args.outcome,
        stake=args.stake,
        odds_taken=args.odds,
    )
    bet_id = repos.bets.add(bet)
    print(
        f"Logged bet #{bet_id}: {args.stake}u @ {args.odds} on {args.book} — "
        f"{args.outcome} ({args.market}) in {event.home} vs {event.away}"
    )
    db.close()


def _run_bet_settle(settings: Settings, args: argparse.Namespace) -> None:
    db = Database(settings.database_path)
    repos = Repositories(db)
    bet = repos.bets.get(args.id)
    if bet is None:
        print(f"No bet with id {args.id}.")
        db.close()
        return
    pnl = settle_pnl(bet.stake, bet.odds_taken, args.result)

    # Capture the sharp closing line: explicit flag wins, else auto from history.
    closing = args.closing_odds
    if closing is None:
        capture_closing_lines(repos, settings.sharp_book)
        refreshed = repos.bets.get(args.id)
        closing = refreshed.closing_odds if refreshed else None
    repos.bets.update_settlement(args.id, closing, args.result, pnl)

    line = f"Settled bet #{args.id}: {args.result}, PnL {pnl:+.2f}u"
    if closing is not None:
        line += f", CLV {closing_line_value(bet.odds_taken, closing):+.2f}%"
    print(line)
    db.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("watch", help="run the engine forever")
    sub.add_parser("report", help="CLV / ROI summary")
    sub.add_parser("health", help="scraper health")
    sub.add_parser("quota", help="show remaining The Odds API credits (free check)")
    sub.add_parser("events", help="list upcoming events and their ids")

    p_serve = sub.add_parser("serve", help="run the web dashboard locally")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8000)

    p_bet = sub.add_parser("bet", help="log and settle bets (for CLV/ROI)")
    bet_sub = p_bet.add_subparsers(dest="bet_command", required=True)

    p_add = bet_sub.add_parser("add", help="log a bet you placed")
    p_add.add_argument("--event-id", type=int, required=True, dest="event_id")
    p_add.add_argument("--book", required=True)
    p_add.add_argument("--market", default="moneyline")
    p_add.add_argument(
        "--outcome", default="home", choices=("home", "away", "draw", "over", "under")
    )
    p_add.add_argument("--stake", type=float, required=True)
    p_add.add_argument("--odds", type=float, required=True, help="decimal odds you took")

    p_settle = bet_sub.add_parser("settle", help="settle a bet and record its result")
    p_settle.add_argument("--id", type=int, required=True)
    p_settle.add_argument("--result", required=True, choices=("win", "loss", "push"))
    p_settle.add_argument(
        "--closing-odds", type=float, default=None, dest="closing_odds",
        help="override the captured sharp closing odds",
    )

    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    if args.command == "watch":
        try:
            asyncio.run(_run_watch(settings))
        except KeyboardInterrupt:
            _log.info("interrupted")
    elif args.command == "report":
        _run_report(settings)
    elif args.command == "health":
        _run_health(settings)
    elif args.command == "quota":
        _run_quota(settings)
    elif args.command == "events":
        _run_events(settings)
    elif args.command == "serve":
        _run_serve(settings, args.host, args.port)
    elif args.command == "bet":
        if args.bet_command == "add":
            _run_bet_add(settings, args)
        elif args.bet_command == "settle":
            _run_bet_settle(settings, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
