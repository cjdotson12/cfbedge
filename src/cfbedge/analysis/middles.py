"""Middles: two books disagree on a number by enough that both bets can win.

Spreads: home +h at one book and away a at another (a is the away spread).
The home side covers when margin (home - away) > -h; the away side covers
when margin < a. Both win when -h < margin < a, so the window is h + a wide.

Totals: over o at one book and under u at another win together when
o < final total < u.

Only whole-number results happen, so a middle counts when at least one
integer lands strictly inside the window; landing on an edge pushes one leg.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from cfbedge.analysis.odds_math import Quote


@dataclass
class Middle:
    game_id: str
    market: str
    first: Quote  # home spread or over
    second: Quote  # away spread or under
    low: float  # window, exclusive
    high: float
    hits: list[int]  # results where both legs win
    hit_return: float  # per 1 unit on each leg, when both win
    miss_return: float  # per 1 unit on each leg, worst case when one wins

    @property
    def width(self) -> float:
        return self.high - self.low


def _integers_between(low: float, high: float) -> list[int]:
    start = math.floor(low) + 1
    end = math.ceil(high) - 1
    return list(range(start, end + 1))


def _returns(a: Quote, b: Quote) -> tuple[float, float]:
    hit = (a.decimal - 1) + (b.decimal - 1)
    miss = min(a.decimal - 2, b.decimal - 2)
    return hit, miss


def find_middles(game_id: str, quotes: list[Quote], max_hits: int = 30) -> list[Middle]:
    out: list[Middle] = []
    home = [q for q in quotes if q.market == "spreads" and q.side == "home" and q.point is not None]
    away = [q for q in quotes if q.market == "spreads" and q.side == "away" and q.point is not None]
    for h in home:
        for a in away:
            if h.book == a.book:
                continue
            low, high = -h.point, a.point
            hits = _integers_between(low, high)
            if hits and len(hits) <= max_hits:
                hit, miss = _returns(h, a)
                out.append(Middle(game_id, "spreads", h, a, low, high, hits, hit, miss))

    overs = [q for q in quotes if q.market == "totals" and q.side == "over" and q.point is not None]
    unders = [q for q in quotes if q.market == "totals" and q.side == "under" and q.point is not None]
    for o in overs:
        for u in unders:
            if o.book == u.book:
                continue
            hits = _integers_between(o.point, u.point)
            if hits and len(hits) <= max_hits:
                hit, miss = _returns(o, u)
                out.append(Middle(game_id, "totals", o, u, o.point, u.point, hits, hit, miss))

    # For each window keep the best-priced pair only.
    best: dict[tuple, Middle] = {}
    for m in out:
        key = (m.market, m.low, m.high)
        if key not in best or m.miss_return > best[key].miss_return:
            best[key] = m
    return sorted(best.values(), key=lambda m: (-len(m.hits), -m.miss_return))
