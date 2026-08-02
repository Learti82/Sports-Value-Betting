"""Typed repository layer over SQLite.

All SQL lives here — nothing else in the codebase writes raw SQL. Each method
takes and returns the dataclasses from :mod:`core.models`. Datetimes are stored
as ISO-8601 strings and always read back timezone-aware; JSON columns are
(de)serialized transparently.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from core.models import (
    Bet,
    Event,
    Opportunity,
    OpportunityType,
    ScraperHealth,
    utcnow,
)
from db.database import Database


def _to_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _from_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


class HealthEvent(Enum):
    """The transition produced by recording a scrape result.

    Only ``WENT_DOWN`` and ``RECOVERED`` are alert-worthy — everything else is
    steady state, so the caller alerts exactly once per transition.
    """

    NONE = "none"
    WENT_DOWN = "went_down"
    RECOVERED = "recovered"


class EventRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert(self, event: Event) -> int:
        """Insert an event or return the id of the matching existing one.

        Idempotent: the UNIQUE constraint makes re-inserting the same event a
        no-op, and we always return the canonical id.
        """
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO events (sport, league, home, away, commence_time)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (sport, league, home, away, commence_time) DO NOTHING
                """,
                (
                    event.sport,
                    event.league,
                    event.home,
                    event.away,
                    _to_iso(event.commence_time),
                ),
            )
            row = conn.execute(
                """
                SELECT id FROM events
                WHERE sport = ? AND league = ? AND home = ? AND away = ?
                  AND commence_time = ?
                """,
                (
                    event.sport,
                    event.league,
                    event.home,
                    event.away,
                    _to_iso(event.commence_time),
                ),
            ).fetchone()
        event_id = int(row["id"])
        event.id = event_id
        return event_id

    def get(self, event_id: int) -> Event | None:
        row = self._db.connection.execute(
            "SELECT * FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        return self._row_to_event(row) if row else None

    def upcoming(self, after: datetime | None = None) -> list[Event]:
        """Events that have not started yet (commence_time in the future)."""
        cutoff = _to_iso(after or utcnow())
        rows = self._db.connection.execute(
            "SELECT * FROM events WHERE commence_time >= ? ORDER BY commence_time",
            (cutoff,),
        ).fetchall()
        return [self._row_to_event(r) for r in rows]

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            id=int(row["id"]),
            sport=row["sport"],
            league=row["league"],
            home=row["home"],
            away=row["away"],
            commence_time=_from_iso(row["commence_time"]),
        )


class OddsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def insert_snapshot(
        self,
        event_id: int,
        bookmaker: str,
        market: str,
        outcome: str,
        decimal_odds: float,
        captured_at: datetime,
    ) -> None:
        """Record one price. Idempotent per (event, book, market, outcome, time)."""
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO odds_snapshots
                    (event_id, bookmaker, market, outcome, decimal_odds, captured_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (event_id, bookmaker, market, outcome, captured_at)
                    DO NOTHING
                """,
                (event_id, bookmaker, market, outcome, decimal_odds, _to_iso(captured_at)),
            )

    def latest_for_event(self, event_id: int, market: str) -> dict[str, dict[str, float]]:
        """Return the most recent odds per (bookmaker, outcome) for a market.

        Shaped as ``{outcome: {bookmaker: decimal_odds}}`` — the unified market
        view the engine consumes.
        """
        rows = self._db.connection.execute(
            """
            SELECT s.bookmaker, s.outcome, s.decimal_odds
            FROM odds_snapshots s
            JOIN (
                SELECT bookmaker, outcome, MAX(captured_at) AS mx
                FROM odds_snapshots
                WHERE event_id = ? AND market = ?
                GROUP BY bookmaker, outcome
            ) latest
              ON s.bookmaker = latest.bookmaker
             AND s.outcome = latest.outcome
             AND s.captured_at = latest.mx
            WHERE s.event_id = ? AND s.market = ?
            """,
            (event_id, market, event_id, market),
        ).fetchall()

        view: dict[str, dict[str, float]] = {}
        for row in rows:
            view.setdefault(row["outcome"], {})[row["bookmaker"]] = float(row["decimal_odds"])
        return view

    def closing_odds(
        self, event_id: int, bookmaker: str, market: str, outcome: str
    ) -> float | None:
        """The last recorded price for an outcome before kickoff (the close)."""
        row = self._db.connection.execute(
            """
            SELECT decimal_odds FROM odds_snapshots
            WHERE event_id = ? AND bookmaker = ? AND market = ? AND outcome = ?
            ORDER BY captured_at DESC
            LIMIT 1
            """,
            (event_id, bookmaker, market, outcome),
        ).fetchone()
        return float(row["decimal_odds"]) if row else None


class OpportunityRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def open_signatures(self) -> set[str]:
        """Signatures of all currently-open opportunities (for dedup)."""
        rows = self._db.connection.execute(
            "SELECT signature FROM opportunities WHERE status = 'open'"
        ).fetchall()
        return {r["signature"] for r in rows}

    def record(self, opp: Opportunity, signature: str) -> bool:
        """Insert a new open opportunity. Returns False if already open.

        The partial unique index on (signature) WHERE status='open' guarantees
        we never re-alert an opportunity that is still live and unchanged.
        """
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO opportunities
                    (type, event_id, signature, details, ev_pct, detected_at, status)
                VALUES (?, ?, ?, ?, ?, ?, 'open')
                ON CONFLICT (signature) WHERE status = 'open' DO NOTHING
                """,
                (
                    opp.type,
                    opp.event_id,
                    signature,
                    json.dumps(opp.details),
                    opp.ev_pct,
                    _to_iso(opp.detected_at),
                ),
            )
            inserted = cur.rowcount > 0
            if inserted and cur.lastrowid is not None:
                opp.id = int(cur.lastrowid)
        return inserted

    def list_open(self, limit: int = 50) -> list[Opportunity]:
        """Open opportunities, most recent first — for the dashboard/report."""
        rows = self._db.connection.execute(
            """
            SELECT id, type, event_id, details, ev_pct, detected_at, status
            FROM opportunities
            WHERE status = 'open'
            ORDER BY detected_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            Opportunity(
                id=int(r["id"]),
                type=r["type"],
                event_id=int(r["event_id"]),
                details=json.loads(r["details"]),
                ev_pct=float(r["ev_pct"]),
                detected_at=_from_iso(r["detected_at"]),
                status=r["status"],
            )
            for r in rows
        ]

    def close_missing(self, still_open_signatures: set[str]) -> int:
        """Close open opportunities whose signature is no longer present."""
        rows = self._db.connection.execute(
            "SELECT id, signature FROM opportunities WHERE status = 'open'"
        ).fetchall()
        to_close = [r["id"] for r in rows if r["signature"] not in still_open_signatures]
        if to_close:
            with self._db.transaction() as conn:
                conn.executemany(
                    "UPDATE opportunities SET status = 'closed' WHERE id = ?",
                    [(i,) for i in to_close],
                )
        return len(to_close)

    def count_since(self, since: datetime, opp_type: OpportunityType | None = None) -> int:
        query = "SELECT COUNT(*) AS c FROM opportunities WHERE detected_at >= ?"
        params: list[Any] = [_to_iso(since)]
        if opp_type is not None:
            query += " AND type = ?"
            params.append(opp_type)
        row = self._db.connection.execute(query, params).fetchone()
        return int(row["c"])


class BetRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, bet: Bet) -> int:
        with self._db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO bets
                    (event_id, bookmaker, market, outcome, stake, odds_taken,
                     closing_odds, result, pnl)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bet.event_id,
                    bet.bookmaker,
                    bet.market,
                    bet.outcome,
                    bet.stake,
                    bet.odds_taken,
                    bet.closing_odds,
                    bet.result,
                    bet.pnl,
                ),
            )
        assert cur.lastrowid is not None
        bet.id = int(cur.lastrowid)
        return bet.id

    def get(self, bet_id: int) -> Bet | None:
        row = self._db.connection.execute(
            "SELECT * FROM bets WHERE id = ?", (bet_id,)
        ).fetchone()
        return self._row_to_bet(row) if row else None

    def update_settlement(
        self, bet_id: int, closing_odds: float | None, result: str, pnl: float | None
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE bets SET closing_odds = ?, result = ?, pnl = ? WHERE id = ?",
                (closing_odds, result, pnl, bet_id),
            )

    def set_closing_odds(self, bet_id: int, closing_odds: float) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE bets SET closing_odds = ? WHERE id = ?", (closing_odds, bet_id)
            )

    def pending_without_closing(self) -> list[Bet]:
        """Bets that still need their closing line captured."""
        rows = self._db.connection.execute(
            "SELECT * FROM bets WHERE closing_odds IS NULL ORDER BY id"
        ).fetchall()
        return [self._row_to_bet(r) for r in rows]

    def all(self) -> list[Bet]:
        rows = self._db.connection.execute("SELECT * FROM bets ORDER BY id").fetchall()
        return [self._row_to_bet(r) for r in rows]

    @staticmethod
    def _row_to_bet(row: sqlite3.Row) -> Bet:
        return Bet(
            id=int(row["id"]),
            event_id=int(row["event_id"]),
            bookmaker=row["bookmaker"],
            market=row["market"],
            outcome=row["outcome"],
            stake=float(row["stake"]),
            odds_taken=float(row["odds_taken"]),
            closing_odds=float(row["closing_odds"]) if row["closing_odds"] is not None else None,
            result=row["result"],
            pnl=float(row["pnl"]) if row["pnl"] is not None else None,
        )


class HealthRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def _get(self, bookmaker: str) -> ScraperHealth | None:
        row = self._db.connection.execute(
            "SELECT * FROM scraper_health WHERE bookmaker = ?", (bookmaker,)
        ).fetchone()
        if row is None:
            return None
        return ScraperHealth(
            bookmaker=row["bookmaker"],
            status=row["status"],
            consecutive_failures=int(row["consecutive_failures"]),
            last_success_at=(
                _from_iso(row["last_success_at"]) if row["last_success_at"] else None
            ),
            last_error=row["last_error"],
        )

    def get(self, bookmaker: str) -> ScraperHealth:
        return self._get(bookmaker) or ScraperHealth(bookmaker=bookmaker)

    def record_success(self, bookmaker: str) -> HealthEvent:
        """Mark a successful scrape; returns RECOVERED if the book was down."""
        current = self._get(bookmaker)
        was_degraded = current is not None and current.status == "degraded"
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO scraper_health
                    (bookmaker, status, consecutive_failures, last_success_at, last_error)
                VALUES (?, 'healthy', 0, ?, NULL)
                ON CONFLICT (bookmaker) DO UPDATE SET
                    status = 'healthy',
                    consecutive_failures = 0,
                    last_success_at = excluded.last_success_at,
                    last_error = NULL
                """,
                (bookmaker, _to_iso(utcnow())),
            )
        return HealthEvent.RECOVERED if was_degraded else HealthEvent.NONE

    def record_failure(self, bookmaker: str, error: str, threshold: int) -> HealthEvent:
        """Increment the failure counter; returns WENT_DOWN on the crossing.

        Returns WENT_DOWN exactly once — when consecutive failures first reach
        ``threshold`` and the book was previously healthy — so the caller
        alerts a single time per outage.
        """
        current = self.get(bookmaker)
        new_count = current.consecutive_failures + 1
        crossing = new_count >= threshold and current.status == "healthy"
        new_status = "degraded" if new_count >= threshold else current.status
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO scraper_health
                    (bookmaker, status, consecutive_failures, last_success_at, last_error)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (bookmaker) DO UPDATE SET
                    status = excluded.status,
                    consecutive_failures = excluded.consecutive_failures,
                    last_error = excluded.last_error
                """,
                (
                    bookmaker,
                    new_status,
                    new_count,
                    _to_iso(current.last_success_at) if current.last_success_at else None,
                    error,
                ),
            )
        return HealthEvent.WENT_DOWN if crossing else HealthEvent.NONE

    def healthy_books(self) -> list[str]:
        rows = self._db.connection.execute(
            "SELECT bookmaker FROM scraper_health WHERE status = 'healthy'"
        ).fetchall()
        return [r["bookmaker"] for r in rows]

    def all(self) -> list[ScraperHealth]:
        rows = self._db.connection.execute(
            "SELECT bookmaker FROM scraper_health ORDER BY bookmaker"
        ).fetchall()
        return [self.get(r["bookmaker"]) for r in rows]


class Repositories:
    """Convenience bundle so callers construct one object, not five."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.events = EventRepository(db)
        self.odds = OddsRepository(db)
        self.opportunities = OpportunityRepository(db)
        self.bets = BetRepository(db)
        self.health = HealthRepository(db)
