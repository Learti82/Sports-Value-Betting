"""SQLite connection management.

A single local file, zero setup. Foreign keys are enforced and WAL mode is
enabled so the writer (the watch loop) and any reader (the report command) do
not block each other.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from db.schema import SCHEMA_STATEMENTS


class Database:
    """Owns the sqlite3 connection and applies the schema on first use.

    ``read_only=True`` opens the file in SQLite read-only mode and skips schema
    creation and WAL — used by the web dashboard so it can run on a read-only
    filesystem (e.g. a Vercel serverless function). It raises if the file does
    not exist, which the caller can treat as "no data yet".
    """

    def __init__(self, path: str | Path, read_only: bool = False) -> None:
        self.path = str(path)
        self.read_only = read_only
        if read_only:
            self._conn = sqlite3.connect(
                f"file:{self.path}?mode=ro", uri=True, check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            return
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._apply_schema()

    def _apply_schema(self) -> None:
        with self.transaction() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Additive migrations for databases created by an older schema."""
        bet_cols = {row["name"] for row in conn.execute("PRAGMA table_info(bets)")}
        if "market" not in bet_cols:
            conn.execute("ALTER TABLE bets ADD COLUMN market TEXT NOT NULL DEFAULT 'moneyline'")
        if "outcome" not in bet_cols:
            conn.execute("ALTER TABLE bets ADD COLUMN outcome TEXT NOT NULL DEFAULT 'home'")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Context manager that commits on success and rolls back on error."""
        try:
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
