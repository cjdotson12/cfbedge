"""ESPN's public site API: schedule, scores, venues and one book's odds, for
college football and the NFL alike.

It needs no key and isn't metered, so it refreshes the slate and scores as
often as the app likes. It is unofficial and can change shape; every field is
read defensively.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import httpx

from cfbedge.sources.http import get_json, iso, parse_time

from cfbedge.leagues import NCAAF, League

ROOT = "https://site.api.espn.com/apis/site/v2/sports"
SEASON_TYPES = {2: "regular", 3: "postseason"}

# ESPN conference ids for FBS.
CONFERENCES = {
    "1": "ACC", "4": "Big 12", "5": "Big Ten", "8": "SEC", "9": "Pac-12",
    "12": "Conference USA", "15": "Mid-American", "17": "Mountain West",
    "18": "FBS Independents", "37": "Sun Belt", "151": "American Athletic",
}


@dataclass
class Price:
    book: str
    market: str  # h2h, spreads, totals
    side: str  # home, away, over, under
    point: float | None
    price: int


@dataclass
class Team:
    school: str
    espn_id: str
    display_name: str
    short_name: str
    abbreviation: str
    mascot: str
    conference: str | None
    color: str | None


@dataclass
class Game:
    id: str
    season: int
    week: int
    season_type: str
    start_time: str | None
    home: Team
    away: Team
    neutral: bool
    conference_game: bool
    venue: str | None
    city: str | None
    state: str | None
    indoor: bool | None
    home_points: int | None
    away_points: int | None
    status: str
    completed: bool
    prices: list[Price] = field(default_factory=list)
    opening: list[Price] = field(default_factory=list)


@dataclass
class Week:
    season_type: str
    week: int
    label: str
    start: str
    end: str


def book_key(name: str) -> str:
    """'DraftKings' -> 'draftkings', the key The Odds API uses for the same book."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _num(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower().lstrip("ou")
    if text in ("", "even", "ev"):
        return 100.0 if text else None
    if text == "pk":
        return 0.0
    try:
        return float(text)
    except ValueError:
        return None


def _american(value) -> int | None:
    n = _num(value)
    if n is None or -100 < n < 100:
        return None
    return int(n)


def _team(competitor: dict, league: str) -> Team:
    t = competitor.get("team", {})
    if league == "nfl":
        # "Kansas City Chiefs": the city alone is ambiguous (two LA and NY teams).
        school = t.get("displayName") or t.get("location", "")
    else:
        school = t.get("location") or t.get("shortDisplayName") or t.get("displayName", "")
    return Team(
        school=school,
        espn_id=str(t.get("id", "")),
        display_name=t.get("displayName", ""),
        short_name=t.get("shortDisplayName", ""),
        abbreviation=t.get("abbreviation", ""),
        mascot=t.get("name", ""),
        conference=CONFERENCES.get(str(t.get("conferenceId", ""))),
        color=t.get("color"),
    )


def _prices(odds: dict, phase: str) -> list[Price]:
    """Moneyline, spread and total for one phase ('close' is current, 'open')."""
    book = book_key((odds.get("provider") or {}).get("name", "espn"))
    out: list[Price] = []

    def side(block: dict | None, key: str) -> dict:
        return ((block or {}).get(key) or {}).get(phase) or {}

    ml = odds.get("moneyline")
    for s in ("home", "away"):
        price = _american(side(ml, s).get("odds"))
        if price is not None:
            out.append(Price(book, "h2h", s, None, price))
    spread = odds.get("pointSpread")
    for s in ("home", "away"):
        d = side(spread, s)
        point, price = _num(d.get("line")), _american(d.get("odds"))
        if point is not None and price is not None:
            out.append(Price(book, "spreads", s, point, price))
    total = odds.get("total")
    for s in ("over", "under"):
        d = side(total, s)
        point, price = _num(d.get("line")), _american(d.get("odds"))
        if point is not None and price is not None:
            out.append(Price(book, "totals", s, point, price))

    # Older responses carry only the summary fields.
    if phase == "close" and not out:
        home_ml = _american((odds.get("homeTeamOdds") or {}).get("moneyLine"))
        away_ml = _american((odds.get("awayTeamOdds") or {}).get("moneyLine"))
        if home_ml and away_ml:
            out += [Price(book, "h2h", "home", None, home_ml), Price(book, "h2h", "away", None, away_ml)]
        spread_value = _num(odds.get("spread"))
        if spread_value is not None:
            out += [Price(book, "spreads", "home", spread_value, -110),
                    Price(book, "spreads", "away", -spread_value, -110)]
        total_value = _num(odds.get("overUnder"))
        if total_value is not None:
            out += [Price(book, "totals", "over", total_value, -110),
                    Price(book, "totals", "under", total_value, -110)]
    return out


def parse_scoreboard(data: dict, league: str = "ncaaf") -> list[Game]:
    games: list[Game] = []
    for event in data.get("events", []):
        comps = event.get("competitions") or []
        if not comps:
            continue
        c = comps[0]
        by_side = {x.get("homeAway"): x for x in c.get("competitors", [])}
        if "home" not in by_side or "away" not in by_side:
            continue
        season_kind = (event.get("season") or {}).get("type")
        if season_kind not in SEASON_TYPES:
            continue  # preseason and all-star games
        status = (c.get("status") or event.get("status") or {}).get("type", {})
        venue = c.get("venue") or {}
        address = venue.get("address") or {}
        season = event.get("season") or {}

        def score(x: dict) -> int | None:
            if status.get("state") == "pre":
                return None
            try:
                return int(x.get("score"))
            except (TypeError, ValueError):
                return None

        odds = (c.get("odds") or [None])[0] or {}
        games.append(
            Game(
                id=str(event.get("id")),
                season=int(season.get("year") or 0),
                week=int((event.get("week") or {}).get("number") or 0),
                season_type=SEASON_TYPES.get(season.get("type"), "regular"),
                start_time=iso(parse_time(event.get("date"))),
                home=_team(by_side["home"], league),
                away=_team(by_side["away"], league),
                neutral=bool(c.get("neutralSite")),
                conference_game=bool(c.get("conferenceCompetition")),
                venue=venue.get("fullName"),
                city=address.get("city"),
                state=address.get("state"),
                indoor=venue.get("indoor"),
                home_points=score(by_side["home"]),
                away_points=score(by_side["away"]),
                status=status.get("shortDetail") or status.get("description") or "",
                completed=bool(status.get("completed")),
                prices=_prices(odds, "close") if odds else [],
                opening=_prices(odds, "open") if odds else [],
            )
        )
    return games


def parse_calendar(data: dict) -> list[Week]:
    weeks: list[Week] = []
    leagues = data.get("leagues") or [{}]
    for block in leagues[0].get("calendar") or []:
        kind = SEASON_TYPES.get(int(block.get("value", 0) or 0))
        if not kind:
            continue
        for entry in block.get("entries") or []:
            weeks.append(
                Week(
                    season_type=kind,
                    week=int(entry.get("value", 0)),
                    label=entry.get("label", ""),
                    start=iso(parse_time(entry.get("startDate"))) or "",
                    end=iso(parse_time(entry.get("endDate"))) or "",
                )
            )
    return weeks


def fetch_scoreboard(
    c: httpx.Client,
    season: int | None = None,
    week: int | None = None,
    season_type: str | None = None,
    league: League = NCAAF,
) -> dict:
    params: dict = {"limit": 400}
    if league.espn_groups:
        params["groups"] = league.espn_groups
    if season:
        params["dates"] = season
    if week is not None:
        params["week"] = week
    if season_type:
        params["seasontype"] = 3 if season_type == "postseason" else 2
    data, _ = get_json(c, "ESPN", f"{ROOT}/{league.espn_path}/scoreboard", params=params)
    return data
