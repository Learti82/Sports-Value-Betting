"""Typed application settings.

Everything tunable — thresholds, sports, books, intervals, anti-blocking knobs
— lives here and is overridable from ``.env`` or the environment with the
``SVB_`` prefix. Nothing in the codebase should hardcode a value that belongs
here.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
]


class Settings(BaseSettings):
    """All runtime configuration. Immutable after load."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="SVB_",
        extra="ignore",
        frozen=True,
    )

    # --- Storage ---------------------------------------------------------
    database_path: str = "svb.db"

    # --- Alerts (Telegram) ----------------------------------------------
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None

    # --- Edge / methodology ---------------------------------------------
    sharp_book: str = "pinnacle"
    min_ev: float = 0.02  # 2% EV threshold to flag a value bet
    kelly_multiplier: float = 0.25  # quarter Kelly
    min_arb_profit_pct: float = 0.5  # ignore razor-thin arbs below this %

    # --- What to scan ----------------------------------------------------
    sports: list[str] = Field(default_factory=lambda: ["soccer"])
    books: list[str] = Field(default_factory=lambda: ["pinnacle", "softbook1", "softbook2"])

    # --- Matching --------------------------------------------------------
    fuzzy_match_threshold: float = 0.85
    commence_time_tolerance_sec: int = 900  # 15 min window to call two events the same
    team_aliases: dict[str, str] = Field(default_factory=dict)

    # --- Scheduling ------------------------------------------------------
    scrape_interval_normal_sec: int = 900  # every 15 min normally
    scrape_interval_near_sec: int = 75  # every ~75s within the near-kickoff window
    near_kickoff_window_sec: int = 3600  # "near" = within 1h of commence
    heartbeat_interval_sec: int = 86_400  # daily "still alive" message

    # --- Scraper resilience / anti-blocking ------------------------------
    health_failure_threshold: int = 3  # consecutive failures before a "down" alert
    request_timeout_sec: float = 20.0
    max_retries: int = 3
    retry_backoff_base_sec: float = 1.0
    min_delay_per_book_sec: float = 2.0  # per-book rate limit floor
    max_extra_delay_sec: float = 2.0  # randomized jitter added on top
    user_agents: list[str] = Field(default_factory=lambda: list(_DEFAULT_USER_AGENTS))

    # --- Per-book endpoints (soft books configured by URL) ---------------
    softbook1_url: str = ""
    softbook2_url: str = ""

    # --- The Odds API (free tier: documented JSON, Pinnacle + soft books) -
    # Sign up free at https://the-odds-api.com for a key (500 req/month, no card).
    # One request returns many bookmakers at once; keep sport_keys short and the
    # scrape interval generous to stay within the free quota.
    the_odds_api_key: str = ""
    the_odds_api_regions: str = "eu"  # eu includes Pinnacle (the sharp reference)
    the_odds_api_sport_keys: list[str] = Field(default_factory=lambda: ["soccer_epl"])
    # Markets to fetch. Each ADDS credit cost: total credits per request =
    # len(markets) x len(regions). h2h=match result, totals=over/under,
    # spreads=handicap. The exotic markets (correct score, BTTS, props) are not
    # available on the free feed.
    the_odds_api_markets: list[str] = Field(
        default_factory=lambda: ["h2h", "totals", "spreads"]
    )

    # --- Logging ---------------------------------------------------------
    log_level: str = "INFO"
    log_json: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once and cache them for the process lifetime."""
    return Settings()
