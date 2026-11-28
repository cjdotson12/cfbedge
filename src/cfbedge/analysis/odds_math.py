"""Odds conversions and vig removal."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Quote:
    """One book's current price on one side of one market."""

    book: str
    market: str  # h2h, spreads, totals
    side: str  # home, away, over, under
    point: float | None
    price: int  # American
    seen: str = ""  # ISO time this price was last confirmed

    @property
    def decimal(self) -> float:
        return american_to_decimal(self.price)


OPPOSITE = {"home": "away", "away": "home", "over": "under", "under": "over"}


def american_to_decimal(american: float) -> float:
    if american >= 100:
        return 1 + american / 100
    if american <= -100:
        return 1 + 100 / -american
    raise ValueError(f"not an American price: {american}")


def decimal_to_american(decimal: float) -> int:
    if decimal <= 1:
        raise ValueError(f"not a decimal price: {decimal}")
    if decimal >= 2:
        return round((decimal - 1) * 100)
    return round(-100 / (decimal - 1))


def implied(american: float) -> float:
    return 1 / american_to_decimal(american)


def no_vig(probs: list[float]) -> list[float]:
    """Multiplicative vig removal: scale implied probabilities to sum to 1."""
    total = sum(probs)
    return [p / total for p in probs]


def no_vig_power(probs: list[float]) -> list[float]:
    """Power method: find k with sum(p^k) = 1. Shades longshots more than
    favorites, which matches how books tend to price them."""
    lo, hi = 0.5, 3.0
    for _ in range(80):
        k = (lo + hi) / 2
        s = sum(p**k for p in probs)
        if s > 1:
            lo = k
        else:
            hi = k
    return [p**k for p in probs]


def fmt_american(price: float | None) -> str:
    if price is None:
        return ""
    price = round(price)
    return f"+{price}" if price > 0 else str(price)


def fmt_point(point: float | None, signed: bool = True) -> str:
    if point is None:
        return ""
    if point == 0 and signed:
        return "PK"
    text = f"{point:g}"
    return f"+{text}" if signed and point > 0 else text


def point_key(market: str, side: str, point: float | None) -> float | None:
    """The point both sides of one line share: the home spread, or the total."""
    if point is None:
        return None
    if market == "spreads":
        return point if side == "home" else -point
    return point
