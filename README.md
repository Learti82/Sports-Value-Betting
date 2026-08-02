# Sports Value-Betting & Arbitrage Engine

A self-running, **100% free / open-source** sports betting *edge-detection*
engine. It does **not** place bets. It scrapes live odds, computes fair
probabilities from a sharp reference book (Pinnacle), and alerts you to:

1. **Value bets** — a soft bookmaker prices an outcome longer than its true
   probability, so expected value is positive.
2. **Arbitrage** — odds across books guarantee a profit whatever the result.

The whole edge is the methodology:

* Use **Pinnacle** as the sharp reference — its odds are the market's best
  estimate of true probability.
* **De-vig** Pinnacle's odds → a no-vig fair probability per outcome.
* Compare that fair probability against every scraped **soft** book:
  `EV per unit = fair_prob × soft_decimal_odds − 1`. Flag markets above a
  configurable EV threshold.
* For arbitrage, find outcome sets across books where `sum(1/odds) < 1` and
  compute the profit-locking stake split.

Truth **always** comes from the sharp book — never from a soft book.

## Stack (all free, no accounts that cost money)

Python 3.11+, [`uv`](https://docs.astral.sh/uv/) for dependencies. SQLite
(local file) for storage, `httpx` + `selectolax` for scraping, `structlog` for
logging, `pydantic-settings` for config, and Telegram (raw bot API over
`httpx`) for alerts. No paid odds API. Playwright is only ever needed for a
genuinely JS-only book — none of the included scrapers require it.

## Install & run

```bash
uv venv --python 3.11
uv pip install -e ".[dev]"

cp .env.example .env      # optional: add Telegram token + soft-book URLs

uv run python -m app watch    # run forever: scrape → scan → alert → sleep
uv run python -m app report   # CLV / ROI summary from logged bets
uv run python -m app health   # current scraper health
uv run python -m app events   # list upcoming events + ids (to log bets)
uv run python -m app bet ...  # log/settle bets for CLV (see below)
uv run python -m app serve    # local web dashboard at http://127.0.0.1:8000
```

## Making it find real bets

Out of the box the engine runs, but to detect *real* opportunities it needs a
real odds source that covers **both** the sharp book (Pinnacle) and at least one
soft book on the same leagues. The recommended free path:

1. Get a free key at [the-odds-api.com](https://the-odds-api.com) (500
   req/month, no card). One call returns Pinnacle **and** many soft books.
2. In `.env`:
   ```
   SVB_BOOKS=["theoddsapi"]
   SVB_THE_ODDS_API_KEY=your_key_here
   SVB_THE_ODDS_API_REGIONS=eu          # eu includes Pinnacle
   SVB_THE_ODDS_API_SPORT_KEYS=["soccer_epl"]
   SVB_THE_ODDS_API_MARKETS=["h2h","totals","spreads"]
   SVB_SCRAPE_INTERVAL_NORMAL_SEC=16000 # 3 markets = 3 credits/req; stay free
   SVB_NEAR_KICKOFF_WINDOW_SEC=0        # disable the 75s speed-up (saves credits)
   ```
3. `uv run python -m app watch` — value/arb opportunities now come from live
   data (Pinnacle de-vigged vs each soft book). Watch `app health` to confirm
   `theoddsapi` is healthy.

**Markets analyzed.** Each market is scanned independently and line-by-line:

* `h2h` → **match result** (home/away/draw)
* `totals` → **over/under**, one comparison per total line (Over 2.5 vs Over 2.5)
* `spreads` → **handicaps**, one comparison per handicap line

Each market multiplies your API credit cost (`credits = markets × regions`), so
budget the scrape interval accordingly. Exotic markets shown on bookmaker sites
(correct score, both-teams-to-score, player props, specials) are **not** in the
free feed and can't be de-vigged against Pinnacle, so they aren't analyzed.

> Trade-off: this is a *documented* free JSON feed rather than raw HTML
> scraping, and needs a free key. It's the only way to get correct, working
> multi-book odds for free. The `pinnacle` / `softbook1` / `softbook2` scrapers
> remain as templates if you'd rather scrape specific sites yourself.

### Logging bets to measure your edge (CLV / ROI)

CLV is the honest test — log the bets you actually place and let the engine
capture Pinnacle's closing line automatically:

```bash
uv run python -m app events                                   # find an event id
uv run python -m app bet add --event-id 12 --book williamhill \
    --outcome home --stake 10 --odds 2.20                     # log a bet
uv run python -m app bet settle --id 1 --result win           # after it settles
uv run python -m app report                                   # ROI + CLV summary
```

When the match kicks off, the running `watch` loop records the sharp closing
odds for your bet's outcome; `settle` (or the next cycle) attaches it and
computes CLV. If your bets don't beat the closing line over a few hundred
samples, there's no edge — and you'll have spent €0 finding out.

## Web dashboard & deploying to Vercel

There is a small **read-only** web dashboard (`web/dashboard.py`, FastAPI) that
renders the open opportunities, scraper health, and CLV/ROI from the same
SQLite file. Run it locally with `uv run python -m app serve` (needs the
`.[web]` extra).

**What Vercel can and cannot do — read this first.** Vercel runs *serverless
functions*: short-lived, stateless, read-only filesystem. That means:

* ✅ Vercel **can** host this **dashboard** (a page + a few JSON endpoints).
* ❌ Vercel **cannot** run `python -m app watch` — there is no always-on process
  — and it cannot keep a SQLite file that scrapers write to (the disk resets
  between requests).

So the scraper must run somewhere always-on (your machine, a small VPS,
Railway/Fly.io, or a GitHub Actions cron) and the dashboard reads what it wrote.
On a fresh Vercel deploy with no shared database, the dashboard automatically
shows **demo data** (clearly labelled) so you can see the UI immediately.

Deploy the dashboard:

```bash
npm i -g vercel     # one-time
vercel              # from the repo root — follow the prompts (link/create project)
vercel --prod       # promote to your production URL
```

The deploy is driven by three files already in the repo:

* `api/index.py` — the serverless entrypoint (exposes the FastAPI `app`)
* `vercel.json` — routes every request to that function via `@vercel/python`
* `requirements.txt` — the minimal runtime deps for the dashboard

To later show **live** data on the deployed dashboard, point it at a database
your always-on `watch` process writes — e.g. swap the read path for a hosted
Postgres/LibSQL and set its URL as a Vercel environment variable. As shipped it
reads a local SQLite file (`SVB_DATABASE_PATH`), which is perfect for local use
and demo-mode on Vercel.

Quality gate:

```bash
uv run pytest        # 113 tests
uv run ruff check .  # lint
uv run mypy          # strict type-check
```

## Configuration

Everything tunable lives in `config/settings.py` and is overridable from `.env`
or the environment with the `SVB_` prefix — thresholds, sports, books, scrape
intervals, matching tolerances and anti-blocking knobs. Nothing is hardcoded.
See `.env.example` for the full list.

## Architecture

```
core/      odds math (pure) + shared domain models
config/    typed Settings (pydantic) + structlog setup
db/        SQLite schema, connection, typed repository layer
scrapers/  BaseScraper framework + Pinnacle & soft-book scrapers + registry
engine/    normalize (matching), scan (opportunities), clv (closing-line value)
alerts/    Telegram formatting + delivery
web/       read-only FastAPI dashboard (deployable to Vercel)
api/       Vercel serverless entrypoint
app.py     the watch/report/health/serve CLI and the run loop
```

Design rules the code holds to:

* **All money/probability math is pure and unit-tested** — no business logic in
  scraper or DB code.
* **Decimal odds internally**; convert only at display edges.
* **Every scraper fails safe and in isolation**: on error it logs, records to
  `scraper_health`, and returns nothing — it never crashes the run or the other
  books.

## Phases

### Phase 1 — Odds math core (`core/odds.py`)

Pure, fully unit-tested functions: `american_to_decimal`,
`fractional_to_decimal`, `implied_prob`, `remove_vig` (multiplicative de-vig,
`[1.90, 1.90] → [0.5, 0.5]`), `expected_value`, `kelly_fraction`
(quarter-Kelly default, `0` when EV ≤ 0), and `detect_arbitrage` (returns an
`ArbResult` with guaranteed return % and stake split when `sum(1/odds) < 1`).

### Phase 2 — Storage (`db/`)

SQLite via stdlib `sqlite3`, one local file, WAL mode, foreign keys on. Tables:
`events`, `odds_snapshots`, `opportunities`, `bets`, `scraper_health`. A typed
repository layer (`db/repository.py`) is the **only** place that writes SQL.
Writes are **idempotent**: UNIQUE constraints + `ON CONFLICT DO NOTHING` mean
re-running never duplicates events or snapshots, while distinct `captured_at`
values are kept as a genuine time series.

### Phase 3 — Scraper framework (`scrapers/`)

`BaseScraper` gives every book retry/backoff, randomized delay, rotating
User-Agents, per-book rate limiting, timeouts, and — critically — a `fetch()`
that **catches every exception**, records it to `scraper_health`, and returns
an empty result instead of propagating. After N consecutive failures it emits a
one-time `⚠️ down` transition; on the next success, a one-time `✅ back online`.
Concrete scrapers implement `_scrape()` only:

* `PinnacleScraper` — the sharp reference, using Pinnacle's structured JSON
  guest API (more stable than HTML).
* `SoftBook1Scraper` (JSON) and `SoftBook2Scraper` (static HTML via
  `selectolax`) — templates with **pure, tested parsers**; point them at real
  books via `SVB_SOFTBOOK1_URL` / `SVB_SOFTBOOK2_URL`.

A `registry` auto-discovers scrapers: drop a `@register`-decorated class into a
new file under `scrapers/` and the book is available everywhere — no edits
elsewhere.

### Phase 4 — Normalization & matching (`engine/normalize.py`)

Canonicalizes team names (accent/punctuation/club-noise stripping, alias map)
and clusters raw odds from different books into the same real-world event using
**fuzzy team-name similarity + a commence-time tolerance** (both must agree).
Deliberately keeps distinguishing words — "Manchester **City**" and
"Manchester **United**" never merge — while abbreviations ("Man City") still
match. Produces the unified `{outcome: {book: decimal_odds}}` view.

### Phase 5 — Opportunity engine (`engine/scan.py`)

Per event+market: de-vig the sharp book → fair probs → scan each soft book for
`EV > min_ev` (with a suggested quarter-Kelly stake). Independently scans the
best price per outcome across all books for arbitrage. Every result carries a
stable `signature` so an unchanged, still-open opportunity is never re-alerted.

### Phase 6 — Alerts (`alerts/telegram.py`)

Pure message formatters (unit-tested) plus a `TelegramNotifier` that delivers
over the free bot API — and degrades to logging when no token is configured, so
the whole system still runs with zero setup. Value, arbitrage, health, and
heartbeat messages all go through the same channel.

### Phase 7 — Self-running loop (`app.py`)

`python -m app watch` runs forever: scrape all books concurrently (failures
isolated), persist, match, scan, alert, then sleep on an **adaptive interval**
that tightens near kickoff (every ~15 min normally, ~75 s within an hour of a
match). Sends a **daily heartbeat** so you know it's alive, and shuts down
cleanly on Ctrl-C. A single broken scraper never stops the loop.

### Phase 8 — CLV tracking (`engine/clv.py`)

Closing-line value and ROI — the honest test of whether the edge is real.
`settle_pnl`, `closing_line_value` (`(taken/closing − 1) × 100`) and
`summarize` (ROI, win rate, average CLV, beat-close rate) are pure and tested;
`python -m app report` prints the summary. If your logged bets don't beat
Pinnacle's closing line over a few hundred samples, there's no edge — and you'll
have spent €0 finding out.

## Honest notes

* "No need to touch it" is the goal, not a guarantee. Scrapers break when sites
  redesign; the self-monitoring means the app **tells you** instead of going
  silently dead. That's the realistic version of low-touch.
* Free + scraping is slower and covers fewer books than a paid feed, so you'll
  catch the slower, less-contested value — not split-second pre-match edges.
* The soft-book scrapers ship as tested templates; their live endpoints and
  selectors must be pointed at real books, and will need occasional adjustment
  when those sites change (again, the health monitor tells you when).
