"""Two-way arbitrage: when the best prices on both sides of a line, taken at
different books, imply less than 100% together, staking both guarantees a
profit whatever happens."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from cfbedge.analysis.odds_math import Quote, point_key

SIDES = {"h2h": ("away", "home"), "spreads": ("away", "home"), "totals": ("over", "under")}


@dataclass
class Leg:
    quote: Quote
    stake: float


@dataclass
class Arb:
    game_id: str
    market: str
    line: float | None  # home spread or total; None for moneyline
    legs: tuple[Leg, Leg]
    margin: float  # sum of implied probabilities, < 1
    profit_pct: float  # guaranteed return on the total staked
    payout: float

    @property
    def profit(self) -> float:
        return self.payout - sum(l.stake for l in self.legs)


def best_by_line(quotes: list[Quote]) -> dict[tuple[str, float | None], dict[str, Quote]]:
    """The best price per side, for each market and shared point."""
    best: dict[tuple[str, float | None], dict[str, Quote]] = defaultdict(dict)
    for q in quotes:
        if q.market not in SIDES:
            continue
        key = (q.market, None if q.market == "h2h" else point_key(q.market, q.side, q.point))
        current = best[key].get(q.side)
        if current is None or q.decimal > current.decimal:
            best[key][q.side] = q
    return best


def stakes(decimals: list[float], bankroll: float) -> tuple[list[float], float]:
    """Stake each side in proportion to its implied probability, so every
    outcome pays the same."""
    inv = [1 / d for d in decimals]
    total = sum(inv)
    payout = bankroll / total
    return [bankroll * i / total for i in inv], payout


def find_arbs(game_id: str, quotes: list[Quote], bankroll: float = 100.0, min_profit: float = 0.0) -> list[Arb]:
    arbs: list[Arb] = []
    for (market, line), sides in best_by_line(quotes).items():
        a, b = SIDES[market]
        if a not in sides or b not in sides:
            continue
        qa, qb = sides[a], sides[b]
        margin = 1 / qa.decimal + 1 / qb.decimal
        if margin >= 1:
            continue
        profit_pct = 1 / margin - 1
        if profit_pct < min_profit:
            continue
        (sa, sb), payout = stakes([qa.decimal, qb.decimal], bankroll)
        arbs.append(Arb(game_id, market, line, (Leg(qa, sa), Leg(qb, sb)), margin, profit_pct, payout))
    arbs.sort(key=lambda x: -x.profit_pct)
    return arbs
