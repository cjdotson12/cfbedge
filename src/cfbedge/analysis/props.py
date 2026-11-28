"""Player props: every book's line on a player, the best price on each side,
arbitrage and +EV at a shared line, and how the player did against that line
in each game this season.

Books often hang different numbers on the same player (Over 236.5 here,
Over 239.5 there), so each player and prop gets one main line: the number
the most books price. Arbs and fair prices are only worked out at that
shared number, where the two sides really are opposites.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median

from cfbedge.analysis.ev import kelly
from cfbedge.analysis.odds_math import american_to_decimal, implied, no_vig

# The Odds API market key, a short label, and the player_games column it is
# settled on. The five main prop types; each costs 1 credit per game pulled.
MARKETS = {
    "player_pass_yds": ("Pass yds", "pass_yds"),
    "player_rush_yds": ("Rush yds", "rush_yds"),
    "player_reception_yds": ("Rec yds", "rec_yds"),
    "player_receptions": ("Receptions", "rec"),
    "player_anytime_td": ("Anytime TD", "td"),
}
DEFAULT_MARKETS = list(MARKETS)
# Anytime TD has no number: "Yes" wins with one touchdown, i.e. over 0.5.
TD_POINT = 0.5

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def player_key(name: str) -> str:
    """One spelling per player across sources: "D.J. Moore", "DJ Moore" and
    "Dj Moore Jr." all become "dj moore"."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[.'’-]", "", text)
    text = re.sub(r"[^a-z ]+", " ", text)
    return " ".join(w for w in text.split() if w not in SUFFIXES)


@dataclass(frozen=True)
class PropQuote:
    book: str
    market: str
    player: str
    side: str  # over or under (Yes / No for anytime TD)
    point: float | None
    price: int | None  # None: a line with no price (ESPN's DraftKings feed)
    seen: str = ""
    open_point: float | None = None
    team: str | None = None

    @property
    def decimal(self) -> float:
        return american_to_decimal(self.price)


@dataclass
class PropLine:
    player: str
    market: str
    point: float
    team: str | None = None
    over: PropQuote | None = None  # best price on each side at the main line
    under: PropQuote | None = None
    books: int = 0  # books pricing the main line
    other_lines: int = 0  # other numbers some books hang on this prop
    open_point: float | None = None
    arb_pct: float | None = None
    fair_over: float | None = None
    ev: float | None = None  # best +EV at the main line, if any clears the threshold
    ev_quote: PropQuote | None = None
    kelly: float | None = None
    quotes: list[PropQuote] = field(default_factory=list)

    @property
    def label(self) -> str:
        return MARKETS.get(self.market, (self.market,))[0]

    @property
    def stat(self) -> str | None:
        return MARKETS.get(self.market, (None, None))[1]


def _main_point(quotes: list[PropQuote]) -> float | None:
    priced = Counter(q.point for q in quotes if q.price is not None and q.point is not None)
    if not priced:
        priced = Counter(q.point for q in quotes if q.point is not None)
    if not priced:
        return None
    top = max(priced.values())
    tied = sorted(p for p, n in priced.items() if n == top)
    return tied[len(tied) // 2]


def summarize(
    quotes: list[PropQuote], ev_threshold: float = 0.02, min_books: int = 3, sharp_books: set[str] | None = None
) -> list[PropLine]:
    by_prop: dict[tuple[str, str], list[PropQuote]] = defaultdict(list)
    for q in quotes:
        by_prop[(player_key(q.player), q.market)].append(q)
    lines = []
    for (_, market), qs in by_prop.items():
        point = _main_point(qs)
        if point is None:
            continue
        at = [q for q in qs if q.point == point]
        priced = [q for q in at if q.price is not None]
        line = PropLine(
            player=max((q.player for q in qs), key=len),
            market=market,
            point=point,
            team=next((q.team for q in qs if q.team), None),
            books=len({q.book for q in priced}),
            other_lines=len({q.point for q in qs if q.point != point}),
            open_point=next((q.open_point for q in qs if q.open_point is not None), None),
            quotes=sorted(qs, key=lambda q: (q.point or 0, q.book, q.side)),
        )
        for side in ("over", "under"):
            best = max((q for q in priced if q.side == side), key=lambda q: q.decimal, default=None)
            setattr(line, side, best)
        if line.over and line.under:
            margin = 1 / line.over.decimal + 1 / line.under.decimal
            if margin < 1:
                line.arb_pct = 1 / margin - 1
        # Fair price: median of each book's de-vigged pair, as for game lines.
        pairs: dict[str, dict[str, PropQuote]] = defaultdict(dict)
        for q in priced:
            pairs[q.book][q.side] = q
        paired = {b: s for b, s in pairs.items() if "over" in s and "under" in s}
        sharp = {b: s for b, s in paired.items() if sharp_books and b in sharp_books}
        source = sharp or paired
        if len(source) >= (1 if sharp else min_books):
            fair = [no_vig([implied(s["over"].price), implied(s["under"].price)])[0] for s in source.values()]
            line.fair_over = median(fair)
            for q in priced:
                p = line.fair_over if q.side == "over" else 1 - line.fair_over
                ev = p * q.decimal - 1
                if ev >= ev_threshold and (line.ev is None or ev > line.ev):
                    line.ev, line.ev_quote, line.kelly = ev, q, kelly(p, q.decimal)
        lines.append(line)
    lines.sort(key=lambda l: (l.team or "~", list(MARKETS).index(l.market) if l.market in MARKETS else 99,
                              -(l.point or 0), l.player))
    return lines


@dataclass
class GameStat:
    seq: int
    opponent: str | None
    value: float


@dataclass
class Record:
    """How a player did against one line: every game this season."""

    games: list[GameStat]  # most recent first
    point: float

    @property
    def hits(self) -> int:
        return sum(1 for g in self.games if g.value > self.point)

    @property
    def average(self) -> float | None:
        return sum(g.value for g in self.games) / len(self.games) if self.games else None


def record(log: list[dict], stat: str, point: float) -> Record:
    games = [GameStat(r["seq"] or 0, r["opponent"], r[stat] or 0.0) for r in log if r.get(stat) is not None]
    games.sort(key=lambda g: -g.seq)
    return Record(games, point)


def match_player(name: str, logs: dict[str, list[dict]]) -> str | None:
    """The key in logs for a prop's player name: exact, else same last name
    and first initial (books write "Gabe Davis", stats say "Gabriel Davis")."""
    key = player_key(name)
    if key in logs:
        return key
    words = key.split()
    if len(words) < 2:
        return None
    found = [k for k in logs if k.split()[-1] == words[-1] and k[:1] == key[:1]]
    return found[0] if len(found) == 1 else None
