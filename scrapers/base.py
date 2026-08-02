"""Base scraper: the safety layer every book inherits.

The single most important property of this project's low-touch promise lives
here: **one book failing must never take the others down.** ``fetch()`` wraps
each concrete scraper so that *any* exception is caught, logged, and recorded to
``scraper_health`` — it never propagates. The framework also provides the
anti-blocking behaviour (per-book rate limiting, randomized delay, rotating
User-Agents) and retry/backoff so individual scrapers only implement parsing.
"""

from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import ClassVar

import httpx

from config.logging import get_logger
from config.settings import Settings
from core.models import RawOdds
from db.repository import HealthEvent, HealthRepository

_log = get_logger("scraper")


@dataclass(frozen=True)
class ScrapeOutcome:
    """Result of a guarded scrape: the odds plus any health transition."""

    book: str
    odds: list[RawOdds]
    health_event: HealthEvent
    ok: bool


class BaseScraper(ABC):
    """Abstract book scraper. Concrete books implement :meth:`_scrape` only."""

    #: Stable identifier for this book. Concrete subclasses must set it.
    book_name: ClassVar[str] = ""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        health: HealthRepository,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        if not self.book_name:
            raise ValueError(f"{type(self).__name__} must set book_name")
        self.settings = settings
        self.client = client
        self.health = health
        self._sleep = sleeper
        self._rng = rng or random.Random()
        self._last_request_at: float = 0.0

    # -- The one method concrete scrapers implement -----------------------
    @abstractmethod
    async def _scrape(self) -> list[RawOdds]:
        """Fetch and parse this book's odds. May raise freely — ``fetch`` guards it."""

    # -- The guarded public entry point -----------------------------------
    async def fetch(self) -> ScrapeOutcome:
        """Run the scraper, catching *everything* so siblings keep running."""
        try:
            odds = await self._scrape()
        except Exception as exc:  # noqa: BLE001 — deliberate catch-all: isolation
            event = self.health.record_failure(
                self.book_name, repr(exc), self.settings.health_failure_threshold
            )
            _log.error(
                "scraper_failed",
                book=self.book_name,
                error=str(exc),
                error_type=type(exc).__name__,
                health_event=event.value,
            )
            return ScrapeOutcome(self.book_name, [], event, ok=False)

        event = self.health.record_success(self.book_name)
        _log.info("scraper_ok", book=self.book_name, n_odds=len(odds))
        return ScrapeOutcome(self.book_name, odds, event, ok=True)

    # -- Shared HTTP helper with retry/backoff & anti-blocking ------------
    async def _get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """GET with per-book rate limiting, UA rotation, timeout and backoff."""
        await self._respect_rate_limit()

        merged_headers = {"User-Agent": self._random_user_agent()}
        if headers:
            merged_headers.update(headers)

        last_exc: Exception | None = None
        for attempt in range(self.settings.max_retries):
            try:
                response = await self.client.get(
                    url,
                    params=params,
                    headers=merged_headers,
                    timeout=self.settings.request_timeout_sec,
                )
                response.raise_for_status()
                return response
            except (httpx.HTTPError, httpx.TimeoutException) as exc:
                last_exc = exc
                backoff = self.settings.retry_backoff_base_sec * (2**attempt)
                _log.warning(
                    "request_retry",
                    book=self.book_name,
                    url=url,
                    attempt=attempt + 1,
                    backoff=backoff,
                    error=str(exc),
                )
                await self._sleep(backoff)
        assert last_exc is not None
        raise last_exc

    async def _respect_rate_limit(self) -> None:
        """Sleep enough to honour the per-book min delay plus random jitter."""
        loop_now = asyncio.get_event_loop().time()
        elapsed = loop_now - self._last_request_at
        jitter = self._rng.uniform(0.0, self.settings.max_extra_delay_sec)
        wait = self.settings.min_delay_per_book_sec + jitter - elapsed
        if wait > 0:
            await self._sleep(wait)
        self._last_request_at = asyncio.get_event_loop().time()

    def _random_user_agent(self) -> str:
        return self._rng.choice(self.settings.user_agents)
