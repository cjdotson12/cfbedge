"""Line movement from stored snapshots."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median

from cfbedge.analysis.odds_math import implied


@dataclass
class Point:
    at: str
    point: float | None
    price: int


@dataclass
class Movement:
    book: str
    market: str
    side: str
    open: Point
    current: Point
    history: list[Point]

    @property
    def point_move(self) -> float:
        if self.open.point is None or self.current.point is None:
            return 0.0
        return self.current.point - self.open.point

    @property
    def prob_move(self) -> float:
        """Change in implied probability; positive means this side got shorter."""
        return implied(self.current.price) - implied(self.open.price)

    def is_big(self, points: float = 1.5, prob: float = 0.05) -> bool:
        if self.market == "h2h":
            return abs(self.prob_move) >= prob
        return abs(self.point_move) >= points


def movements(snapshots, opening=()) -> list[Movement]:
    """`snapshots`: rows with book, market, side, point, price, fetched_at,
    oldest first. `opening`: rows with book, market, side, point, price, used
    as the start when cfbedge first saw the line after it opened."""
    series: dict[tuple, list[Point]] = defaultdict(list)
    for s in snapshots:
        series[(s["book"], s["market"], s["side"])].append(Point(s["fetched_at"], s["point"], s["price"]))
    opens = {(o["book"], o["market"], o["side"]): Point("open", o["point"], o["price"]) for o in opening}
    out = []
    for key, points in series.items():
        start = opens.get(key, points[0])
        out.append(Movement(*key, open=start, current=points[-1], history=points))
    return out


def consensus_series(snapshots, market: str, side: str) -> list[tuple[str, float]]:
    """The median point (spreads, totals) or implied probability (h2h) across
    books at each pull, carrying each book's last value forward."""
    latest: dict[str, float] = {}
    out: list[tuple[str, float]] = []
    rows = [s for s in snapshots if s["market"] == market and s["side"] == side]
    for at in sorted({s["fetched_at"] for s in rows}):
        for s in rows:
            if s["fetched_at"] == at:
                value = implied(s["price"]) if market == "h2h" else s["point"]
                if value is not None:
                    latest[s["book"]] = value
        if latest:
            out.append((at, median(latest.values())))
    return out
