"""Normalization & cross-book matching.

Different books spell the same team differently ("Man Utd", "Manchester
United", "Manchester Utd FC") and there is no shared event id across books, so
before we can compare prices we must line the same real-world match up from
every book. This is the fiddliest part of the whole system and is therefore
pure and heavily unit-tested.

Approach:

1. Canonicalize team names (lowercase, strip club noise, apply aliases).
2. Cluster raw odds into events by fuzzy team-name similarity **and** a
   commence-time tolerance — both must agree.
3. Emit a unified per-market view ``{outcome: {book: decimal_odds}}``.

The sharp book seeds each cluster so the canonical team names/kickoff come from
the most reliable source.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher

from core.models import RawOdds

# Generic club-form suffixes/abbreviations that carry no *distinguishing*
# signal. Deliberately conservative: words like "City"/"United"/"Town" are kept
# because they separate real clubs (Manchester City vs Manchester United).
_NOISE_TOKENS = frozenset(
    {"fc", "cf", "sc", "afc", "ac", "cd", "sk", "bk", "sv", "if", "club", "calcio"}
)
_PUNCT_RE = re.compile(r"[^a-z0-9\s]")
_WS_RE = re.compile(r"\s+")


def canonical_team(name: str, aliases: dict[str, str] | None = None) -> str:
    """Reduce a team name to a canonical comparison key.

    Lowercases, strips accents and punctuation, applies an optional alias map,
    and drops common club-noise tokens. Falls back to the punctuation-stripped
    form if removing noise would leave nothing (e.g. a team literally called
    "City").
    """
    aliases = aliases or {}
    lowered = name.strip().lower()
    if lowered in aliases:
        lowered = aliases[lowered].lower()

    # Strip accents: "Malmö" -> "malmo".
    decomposed = unicodedata.normalize("NFKD", lowered)
    ascii_only = "".join(c for c in decomposed if not unicodedata.combining(c))

    cleaned = _PUNCT_RE.sub(" ", ascii_only)
    tokens = [t for t in _WS_RE.sub(" ", cleaned).strip().split(" ") if t]
    kept = [t for t in tokens if t not in _NOISE_TOKENS]
    result = " ".join(kept)
    if not result:  # everything was noise; keep the raw tokens instead
        result = " ".join(tokens)
    return result


def _pair_score(x: str, y: str) -> float:
    """Similarity of two single tokens, with a prefix/abbreviation bonus.

    "man" vs "manchester" scores high (one is a prefix of the other) so common
    abbreviations line up; otherwise fall back to character similarity.
    """
    if x == y:
        return 1.0
    if len(x) >= 3 and len(y) >= 3 and (x.startswith(y) or y.startswith(x)):
        return 0.92
    return SequenceMatcher(None, x, y).ratio()


def _token_set_similarity(a_tokens: list[str], b_tokens: list[str]) -> float:
    """Average best-match score of the shorter token list against the longer.

    This tolerates extra words on one side ("Man City" vs "Manchester City FC")
    while still keeping genuinely different clubs apart.
    """
    if not a_tokens or not b_tokens:
        return 0.0
    short, long = (
        (a_tokens, b_tokens) if len(a_tokens) <= len(b_tokens) else (b_tokens, a_tokens)
    )
    return sum(max(_pair_score(t, u) for u in long) for t in short) / len(short)


def team_similarity(a: str, b: str, aliases: dict[str, str] | None = None) -> float:
    """Similarity in [0, 1] between two team names after canonicalization.

    Takes the stronger of a whole-string character ratio and a token-set score,
    so both spelling variants and word-order/abbreviation differences match.
    """
    ca, cb = canonical_team(a, aliases), canonical_team(b, aliases)
    if ca == cb:
        return 1.0
    full = SequenceMatcher(None, ca, cb).ratio()
    token = _token_set_similarity(ca.split(), cb.split())
    return max(full, token)


@dataclass
class MatchedEvent:
    """One real-world match, assembled from one or more books' odds."""

    sport: str
    league: str
    home: str
    away: str
    commence_time: datetime
    odds: list[RawOdds] = field(default_factory=list)

    @property
    def books(self) -> set[str]:
        return {o.bookmaker for o in self.odds}


def _events_match(
    ev: MatchedEvent,
    odds: RawOdds,
    threshold: float,
    tolerance_sec: int,
    aliases: dict[str, str] | None,
) -> bool:
    if ev.sport.lower() != odds.sport.lower():
        return False
    if abs((ev.commence_time - odds.commence_time).total_seconds()) > tolerance_sec:
        return False
    home_sim = team_similarity(ev.home, odds.home_team, aliases)
    away_sim = team_similarity(ev.away, odds.away_team, aliases)
    return home_sim >= threshold and away_sim >= threshold


def match_events(
    raw: list[RawOdds],
    sharp_book: str,
    fuzzy_threshold: float = 0.85,
    commence_tolerance_sec: int = 900,
    aliases: dict[str, str] | None = None,
) -> list[MatchedEvent]:
    """Cluster raw odds from many books into unified events.

    Odds from the sharp book are processed first so each cluster's canonical
    identity (team names, kickoff time) comes from the sharp reference.
    """
    # Sharp book first, then stable order, so clusters seed from the sharp book.
    ordered = sorted(raw, key=lambda o: (o.bookmaker != sharp_book, o.commence_time))

    clusters: list[MatchedEvent] = []
    for odds in ordered:
        placed = False
        for ev in clusters:
            if _events_match(ev, odds, fuzzy_threshold, commence_tolerance_sec, aliases):
                ev.odds.append(odds)
                placed = True
                break
        if not placed:
            clusters.append(
                MatchedEvent(
                    sport=odds.sport,
                    league=odds.league,
                    home=odds.home_team,
                    away=odds.away_team,
                    commence_time=odds.commence_time,
                    odds=[odds],
                )
            )
    return clusters


def build_market_view(event: MatchedEvent, market: str) -> dict[str, dict[str, float]]:
    """Unified ``{outcome: {book: decimal_odds}}`` view for one market.

    When a book has several snapshots for the same outcome, the most recent
    (by ``captured_at``) wins.
    """
    latest: dict[tuple[str, str], RawOdds] = {}
    for o in event.odds:
        if o.market != market:
            continue
        key = (o.outcome, o.bookmaker)
        prev = latest.get(key)
        if prev is None or o.captured_at > prev.captured_at:
            latest[key] = o

    view: dict[str, dict[str, float]] = {}
    for (outcome, book), o in latest.items():
        view.setdefault(outcome, {})[book] = o.decimal_odds
    return view


def markets_in(event: MatchedEvent) -> set[str]:
    """Distinct markets present for an event."""
    return {o.market for o in event.odds}
