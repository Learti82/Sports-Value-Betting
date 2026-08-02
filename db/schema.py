"""SQLite schema DDL.

Idempotency is enforced at the schema level via UNIQUE constraints so that
re-running a scrape never duplicates rows:

* an event is unique by (sport, league, home, away, commence_time)
* a snapshot is unique by (event_id, bookmaker, market, outcome, captured_at)

Writes use ``INSERT ... ON CONFLICT DO NOTHING`` / ``INSERT OR IGNORE`` so the
uniqueness is the single source of truth, not scattered application checks.
"""

from __future__ import annotations

SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS events (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        sport          TEXT NOT NULL,
        league         TEXT NOT NULL,
        home           TEXT NOT NULL,
        away           TEXT NOT NULL,
        commence_time  TEXT NOT NULL,
        UNIQUE (sport, league, home, away, commence_time)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS odds_snapshots (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id       INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        bookmaker      TEXT NOT NULL,
        market         TEXT NOT NULL,
        outcome        TEXT NOT NULL,
        decimal_odds   REAL NOT NULL,
        captured_at    TEXT NOT NULL,
        UNIQUE (event_id, bookmaker, market, outcome, captured_at)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_snapshots_event
        ON odds_snapshots (event_id, market, bookmaker)
    """,
    """
    CREATE TABLE IF NOT EXISTS opportunities (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        type           TEXT NOT NULL CHECK (type IN ('value', 'arb')),
        event_id       INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        signature      TEXT NOT NULL,
        details        TEXT NOT NULL,
        ev_pct         REAL NOT NULL,
        detected_at    TEXT NOT NULL,
        status         TEXT NOT NULL DEFAULT 'open'
                       CHECK (status IN ('open', 'closed'))
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_open_opportunity
        ON opportunities (signature)
        WHERE status = 'open'
    """,
    """
    CREATE TABLE IF NOT EXISTS bets (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id       INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
        bookmaker      TEXT NOT NULL,
        market         TEXT NOT NULL DEFAULT 'moneyline',
        outcome        TEXT NOT NULL DEFAULT 'home',
        stake          REAL NOT NULL,
        odds_taken     REAL NOT NULL,
        closing_odds   REAL,
        result         TEXT NOT NULL DEFAULT 'pending'
                       CHECK (result IN ('win', 'loss', 'push', 'pending')),
        pnl            REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS scraper_health (
        bookmaker             TEXT PRIMARY KEY,
        status                TEXT NOT NULL DEFAULT 'healthy'
                              CHECK (status IN ('healthy', 'degraded')),
        consecutive_failures  INTEGER NOT NULL DEFAULT 0,
        last_success_at       TEXT,
        last_error            TEXT
    )
    """,
)
