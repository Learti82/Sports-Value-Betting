"""A small, read-only web dashboard over the engine's SQLite data.

Why read-only: this is designed to run as a **serverless function** (e.g. on
Vercel), where the filesystem is read-only and no long-running process exists.
It therefore never writes and never scrapes — it just renders whatever the
`watch` loop has already stored. When there is no populated database (as on a
fresh Vercel deploy) it falls back to **built-in demo data** so the page is
never blank.

The scraping daemon (`python -m app watch`) must run somewhere always-on and
share the SQLite file with this dashboard; Vercel alone cannot host it.

Endpoints:
    GET /                  HTML dashboard
    GET /api/opportunities JSON list of open opportunities
    GET /api/health        JSON scraper-health list
    GET /api/report        JSON CLV/ROI summary
    GET /healthz           liveness probe
"""

from __future__ import annotations

import html
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from config.settings import Settings, get_settings
from core.models import ScraperHealth
from db.database import Database
from db.repository import BetRepository, HealthRepository, OpportunityRepository
from engine.clv import BetSummary, summarize


@dataclass
class DashboardData:
    value_opps: list[dict[str, Any]]
    arb_opps: list[dict[str, Any]]
    health: list[ScraperHealth]
    summary: BetSummary
    is_demo: bool


# ---------------------------------------------------------------------------
# Data loading (real DB if present, else demo)
# ---------------------------------------------------------------------------


def _load_real(settings: Settings) -> DashboardData | None:
    """Load from the SQLite file read-only. Returns None if unavailable/empty."""
    try:
        db = Database(settings.database_path, read_only=True)
    except Exception:
        # File missing / unreadable (e.g. fresh Vercel deploy) -> fall back.
        return None
    try:
        opps = OpportunityRepository(db).list_open(100)
        health = HealthRepository(db).all()
        summary = summarize(BetRepository(db).all())
    except Exception:
        db.close()
        return None
    db.close()

    if not opps and not health and summary.n_bets == 0:
        return None

    value = [o.details for o in opps if o.type == "value"]
    arb = [o.details for o in opps if o.type == "arb"]
    return DashboardData(value, arb, health, summary, is_demo=False)


def _demo_data() -> DashboardData:
    soon = (datetime.now(tz=UTC) + timedelta(hours=3)).replace(microsecond=0)
    later = (datetime.now(tz=UTC) + timedelta(hours=6)).replace(microsecond=0)
    value = [
        {
            "sport": "soccer", "league": "EPL",
            "home": "Arsenal", "away": "Chelsea",
            "commence_time": soon.isoformat(), "market": "moneyline",
            "outcome": "home", "book": "softbook1", "soft_odds": 2.20,
            "sharp_book": "pinnacle", "fair_prob": 0.4739, "fair_decimal": 2.11,
            "ev_pct": 4.26, "kelly_fraction": 0.0104,
        },
        {
            "sport": "soccer", "league": "La Liga",
            "home": "Sevilla", "away": "Valencia",
            "commence_time": later.isoformat(), "market": "moneyline",
            "outcome": "draw", "book": "softbook2", "soft_odds": 3.60,
            "sharp_book": "pinnacle", "fair_prob": 0.30, "fair_decimal": 3.33,
            "ev_pct": 8.00, "kelly_fraction": 0.0154,
        },
    ]
    arb = [
        {
            "sport": "soccer", "league": "Serie A",
            "home": "Inter", "away": "Milan",
            "commence_time": later.isoformat(), "market": "moneyline",
            "profit_pct": 2.44,
            "legs": [
                {"outcome": "home", "book": "softbook1", "odds": 2.10, "stake_pct": 49.4},
                {"outcome": "away", "book": "softbook2", "odds": 2.05, "stake_pct": 50.6},
            ],
        }
    ]
    health = [
        ScraperHealth("pinnacle", "healthy", 0, datetime.now(tz=UTC), None),
        ScraperHealth("softbook1", "healthy", 0, datetime.now(tz=UTC), None),
        ScraperHealth("softbook2", "degraded", 4, None, "HTTP 503 from source"),
    ]
    summary = BetSummary(
        n_bets=42, n_settled=40, total_staked=400.0, total_pnl=27.5,
        roi_pct=6.875, win_rate_pct=52.5, n_with_clv=40,
        avg_clv_pct=1.8, beat_close_rate_pct=62.5,
    )
    return DashboardData(value, arb, health, summary, is_demo=True)


def load_dashboard(settings: Settings) -> DashboardData:
    return _load_real(settings) or _demo_data()


# ---------------------------------------------------------------------------
# HTML rendering (server-side, no build step, theme-aware)
# ---------------------------------------------------------------------------


def _esc(value: object) -> str:
    return html.escape(str(value))


def _kickoff(iso: str) -> str:
    return iso.replace("T", " ").replace("+00:00", " UTC")


def _value_card(v: dict[str, Any]) -> str:
    return f"""
    <div class="card value">
      <div class="row"><span class="tag value">VALUE</span>
        <span class="ev">+{_esc(v['ev_pct'])}% EV</span></div>
      <h3>{_esc(v['home'])} <span class="vs">vs</span> {_esc(v['away'])}</h3>
      <div class="meta">{_esc(v['league'])} · {_esc(_kickoff(v['commence_time']))}</div>
      <div class="detail">
        <b>{_esc(v['outcome'])}</b> @ <b>{_esc(v['soft_odds'])}</b>
        on <b>{_esc(v['book'])}</b>
      </div>
      <div class="detail muted">
        {_esc(v['sharp_book'])} fair {round(float(v['fair_prob']) * 100, 1)}%
        (fair odds {_esc(v['fair_decimal'])}) ·
        stake {round(float(v['kelly_fraction']) * 100, 2)}% (¼-Kelly)
      </div>
    </div>"""


def _arb_card(a: dict[str, Any]) -> str:
    legs = "".join(
        f"<li><b>{_esc(leg['outcome'])}</b>: {_esc(leg['book'])} @ "
        f"{_esc(leg['odds'])} → stake {_esc(leg['stake_pct'])}%</li>"
        for leg in a["legs"]
    )
    return f"""
    <div class="card arb">
      <div class="row"><span class="tag arb">ARB</span>
        <span class="ev">+{_esc(a['profit_pct'])}% locked</span></div>
      <h3>{_esc(a['home'])} <span class="vs">vs</span> {_esc(a['away'])}</h3>
      <div class="meta">{_esc(a['league'])} · {_esc(_kickoff(a['commence_time']))}</div>
      <ul class="legs">{legs}</ul>
    </div>"""


def _health_row(h: ScraperHealth) -> str:
    dot = "ok" if h.status == "healthy" else "down"
    last = h.last_success_at.isoformat() if h.last_success_at else "never"
    return (
        f"<tr><td><span class='dot {dot}'></span>{_esc(h.bookmaker)}</td>"
        f"<td>{_esc(h.status)}</td><td>{_esc(h.consecutive_failures)}</td>"
        f"<td class='muted'>{_esc(last)}</td></tr>"
    )


def render_html(data: DashboardData) -> str:
    demo_banner = (
        "<div class='banner'>Showing <b>demo data</b> — no populated database "
        "found. Run <code>python -m app watch</code> on an always-on host that "
        "shares this SQLite file to see live opportunities.</div>"
        if data.is_demo
        else ""
    )
    values = "".join(_value_card(v) for v in data.value_opps) or _empty("No open value bets.")
    arbs = "".join(_arb_card(a) for a in data.arb_opps) or _empty("No open arbitrage.")
    health_rows = "".join(_health_row(h) for h in data.health) or (
        "<tr><td colspan='4' class='muted'>No scraper activity yet.</td></tr>"
    )
    s = data.summary
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Value-Betting Engine · Dashboard</title>
<style>{_CSS}</style>
</head><body>
<header>
  <h1>⚽ Value-Betting &amp; Arbitrage Engine</h1>
  <p class="sub">Read-only dashboard · fair prices from the sharp book (Pinnacle)</p>
</header>
{demo_banner}
<main>
  <section class="stats">
    <div class="stat"><span class="n">{s.roi_pct:+.2f}%</span><span class="l">ROI</span></div>
    <div class="stat"><span class="n">{s.avg_clv_pct:+.2f}%</span>
      <span class="l">Avg CLV</span></div>
    <div class="stat"><span class="n">{s.beat_close_rate_pct:.0f}%</span>
      <span class="l">Beat close</span></div>
    <div class="stat"><span class="n">{s.n_bets}</span>
      <span class="l">Bets logged</span></div>
    <div class="stat"><span class="n">{s.win_rate_pct:.0f}%</span>
      <span class="l">Win rate</span></div>
  </section>

  <h2>Value bets</h2>
  <div class="grid">{values}</div>

  <h2>Arbitrage</h2>
  <div class="grid">{arbs}</div>

  <h2>Scraper health</h2>
  <table><thead><tr><th>Book</th><th>Status</th><th>Fails</th><th>Last success</th></tr></thead>
  <tbody>{health_rows}</tbody></table>
</main>
<footer>Data via <code>/api/opportunities</code>, <code>/api/health</code>,
<code>/api/report</code>. This engine detects edges — it does not place bets.</footer>
</body></html>"""


def _empty(text: str) -> str:
    return f"<div class='empty muted'>{_esc(text)}</div>"


_CSS = """
:root{--bg:#f7f8fa;--fg:#1a1c20;--muted:#697;--card:#fff;--line:#e5e7eb;
--val:#0a7d33;--arb:#7c3aed;--down:#dc2626;--ok:#16a34a}
@media(prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#8b949e;
--card:#161b22;--line:#30363d;--val:#3fb950;--arb:#a371f7;--down:#f85149;--ok:#3fb950}}
:root[data-theme=dark]{--bg:#0d1117;--fg:#e6edf3;--muted:#8b949e;--card:#161b22;
--line:#30363d;--val:#3fb950;--arb:#a371f7;--down:#f85149;--ok:#3fb950}
:root[data-theme=light]{--bg:#f7f8fa;--fg:#1a1c20;--muted:#697;--card:#fff;
--line:#e5e7eb;--val:#0a7d33;--arb:#7c3aed;--down:#dc2626;--ok:#16a34a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{padding:28px 20px 8px}h1{margin:0;font-size:1.5rem}
.sub{color:var(--muted);margin:4px 0 0}
main{padding:8px 20px 40px;max-width:1100px;margin:0 auto}
h2{margin:28px 0 12px;font-size:1.1rem;border-bottom:1px solid var(--line);padding-bottom:6px}
.banner{max-width:1100px;margin:12px auto;padding:10px 14px;background:var(--card);
border:1px solid var(--line);border-left:3px solid var(--arb);border-radius:8px;
color:var(--muted)}.banner code{color:var(--fg)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:12px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:14px;text-align:center}.stat .n{display:block;font-size:1.4rem;font-weight:700}
.stat .l{color:var(--muted);font-size:.8rem}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.card h3{margin:6px 0 2px;font-size:1.05rem}.vs{color:var(--muted);font-weight:400}
.meta{color:var(--muted);font-size:.85rem;margin-bottom:8px}
.detail{margin-top:4px}.muted{color:var(--muted)}
.row{display:flex;justify-content:space-between;align-items:center}
.tag{font-size:.7rem;font-weight:700;padding:2px 7px;border-radius:20px;letter-spacing:.5px}
.tag.value{background:color-mix(in srgb,var(--val) 18%,transparent);color:var(--val)}
.tag.arb{background:color-mix(in srgb,var(--arb) 18%,transparent);color:var(--arb)}
.ev{font-weight:700}.card.value .ev{color:var(--val)}.card.arb .ev{color:var(--arb)}
.legs{margin:8px 0 0;padding-left:18px}.legs li{margin:2px 0}
.empty{padding:14px;border:1px dashed var(--line);border-radius:10px}
table{width:100%;border-collapse:collapse;background:var(--card);
border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:9px 12px;border-bottom:1px solid var(--line)}
th{font-size:.8rem;color:var(--muted)}tr:last-child td{border-bottom:0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px}
.dot.ok{background:var(--ok)}.dot.down{background:var(--down)}
footer{color:var(--muted);text-align:center;padding:20px;font-size:.85rem}
footer code{color:var(--fg)}
"""


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    application = FastAPI(title="Value-Betting Engine Dashboard", docs_url="/api/docs")

    @application.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(render_html(load_dashboard(cfg)))

    @application.get("/api/opportunities")
    def api_opportunities() -> JSONResponse:
        data = load_dashboard(cfg)
        return JSONResponse(
            {"is_demo": data.is_demo, "value": data.value_opps, "arb": data.arb_opps}
        )

    @application.get("/api/health")
    def api_health() -> JSONResponse:
        data = load_dashboard(cfg)
        return JSONResponse(
            {
                "is_demo": data.is_demo,
                "books": [
                    {
                        "bookmaker": h.bookmaker,
                        "status": h.status,
                        "consecutive_failures": h.consecutive_failures,
                        "last_success_at": (
                            h.last_success_at.isoformat() if h.last_success_at else None
                        ),
                        "last_error": h.last_error,
                    }
                    for h in data.health
                ],
            }
        )

    @application.get("/api/report")
    def api_report() -> JSONResponse:
        data = load_dashboard(cfg)
        return JSONResponse({"is_demo": data.is_demo, **asdict(data.summary)})

    @application.get("/healthz")
    def healthz() -> JSONResponse:
        return JSONResponse({"ok": True})

    return application


#: Module-level ASGI app that Vercel's Python runtime imports.
app = create_app()
