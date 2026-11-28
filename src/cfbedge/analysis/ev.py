"""+EV lines: prices better than the market's own fair estimate.

Each book's two prices on a line are de-vigged into fair probabilities; the
consensus is their median (or the sharp books' median when any sharp book
prices the line). A price is +EV when fair probability x decimal price > 1.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from cfbedge.analysis.arbitrage import SIDES
from cfbedge.analysis.odds_math import Quote, implied, no_vig, point_key


@dataclass
class EVBet:
    game_id: str
    quote: Quote
    line: float | None
    fair_prob: float
    ev: float  # expected return per unit staked
    kelly: float  # full-Kelly fraction of bankroll
    books_in_consensus: int
    sharp: bool


def fair_probs(
    quotes: list[Quote], sharp_books: set[str] | None = None, min_books: int = 2
) -> dict[tuple[str, float | None], tuple[dict[str, float], int, bool]]:
    """Consensus fair probability per side, for each market and shared point."""
    by_line: dict[tuple[str, float | None], dict[str, dict[str, Quote]]] = defaultdict(lambda: defaultdict(dict))
    for q in quotes:
        if q.market not in SIDES:
            continue
        key = (q.market, None if q.market == "h2h" else point_key(q.market, q.side, q.point))
        by_line[key][q.book][q.side] = q

    out = {}
    for key, books in by_line.items():
        a, b = SIDES[key[0]]
        paired = {book: s for book, s in books.items() if a in s and b in s}
        sharp = {book: s for book, s in paired.items() if sharp_books and book in sharp_books}
        source = sharp or paired
        if len(source) < (1 if sharp else min_books):
            continue
        fa, fb = [], []
        for s in source.values():
            pa, pb = no_vig([implied(s[a].price), implied(s[b].price)])
            fa.append(pa)
            fb.append(pb)
        ma, mb = median(fa), median(fb)
        total = ma + mb
        out[key] = ({a: ma / total, b: mb / total}, len(source), bool(sharp))
    return out


def kelly(prob: float, decimal: float) -> float:
    b = decimal - 1
    return max(0.0, (b * prob - (1 - prob)) / b) if b > 0 else 0.0


def find_ev(
    game_id: str,
    quotes: list[Quote],
    threshold: float = 0.02,
    sharp_books: set[str] | None = None,
    min_books: int = 3,
) -> list[EVBet]:
    fair = fair_probs(quotes, sharp_books, min_books)
    bets: list[EVBet] = []
    for q in quotes:
        if q.market not in SIDES:
            continue
        key = (q.market, None if q.market == "h2h" else point_key(q.market, q.side, q.point))
        if key not in fair:
            continue
        probs, n, sharp = fair[key]
        p = probs[q.side]
        ev = p * q.decimal - 1
        if ev >= threshold:
            bets.append(EVBet(game_id, q, key[1], p, ev, kelly(p, q.decimal), n, sharp))
    bets.sort(key=lambda x: -x.ev)
    return bets
