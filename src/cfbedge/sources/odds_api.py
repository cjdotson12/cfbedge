"""The Odds API: the one free feed with every major US sportsbook.

The free plan gives 500 credits a month. /events is free; /odds costs
markets x regions credits per call regardless of how many games come back,
so one call fetches the whole slate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from cfbedge.sources.http import SourceError, get_json, iso, parse_time

BASE = "https://api.the-odds-api.com/v4/sports"
SIGNUP_URL = "https://the-odds-api.com/#get-access"


@dataclass
class Outcome:
    book: str
    book_title: str
    market: str
    side: str
    point: float | None
    price: int
    updated: str | None


@dataclass
class Event:
    id: str
    commence_time: str | None
    home_team: str
    away_team: str
    outcomes: list[Outcome] = field(default_factory=list)


@dataclass
class Usage:
    remaining: int | None
    used: int | None
    last_cost: int | None


def _int_header(response: httpx.Response, name: str) -> int | None:
    value = response.headers.get(name)
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


def usage_from(response: httpx.Response) -> Usage:
    return Usage(
        remaining=_int_header(response, "x-requests-remaining"),
        used=_int_header(response, "x-requests-used"),
        last_cost=_int_header(response, "x-requests-last"),
    )


def parse_events(data: list) -> list[Event]:
    events: list[Event] = []
    for e in data or []:
        home, away = e.get("home_team", ""), e.get("away_team", "")
        event = Event(
            id=str(e.get("id")),
            commence_time=iso(parse_time(e.get("commence_time"))),
            home_team=home,
            away_team=away,
        )
        for bm in e.get("bookmakers") or []:
            for market in bm.get("markets") or []:
                key = market.get("key")
                for o in market.get("outcomes") or []:
                    name = o.get("name", "")
                    if key in ("h2h", "spreads"):
                        side = "home" if name == home else "away" if name == away else None
                    elif key == "totals":
                        side = name.lower() if name.lower() in ("over", "under") else None
                    else:
                        side = None
                    price = o.get("price")
                    if side is None or price is None:
                        continue
                    event.outcomes.append(
                        Outcome(
                            book=bm.get("key", ""),
                            book_title=bm.get("title", ""),
                            market=key,
                            side=side,
                            point=o.get("point"),
                            price=int(price),
                            updated=market.get("last_update") or bm.get("last_update"),
                        )
                    )
        events.append(event)
    return events


def fetch_events(c: httpx.Client, api_key: str, sport: str = "americanfootball_ncaaf") -> tuple[list[Event], Usage]:
    """Upcoming games with no odds. Costs no credits."""
    if not api_key:
        raise SourceError("The Odds API key isn't set")
    data, response = get_json(c, "The Odds API", f"{BASE}/{sport}/events", params={"apiKey": api_key, "dateFormat": "iso"})
    return parse_events(data), usage_from(response)


def fetch_odds(
    c: httpx.Client, api_key: str, regions: str, markets: str, sport: str = "americanfootball_ncaaf"
) -> tuple[list[Event], Usage]:
    if not api_key:
        raise SourceError("The Odds API key isn't set")
    params = {
        "apiKey": api_key,
        "regions": regions,
        "markets": markets,
        "oddsFormat": "american",
        "dateFormat": "iso",
    }
    data, response = get_json(c, "The Odds API", f"{BASE}/{sport}/odds", params=params)
    return parse_events(data), usage_from(response)


@dataclass
class PropOutcome:
    book: str
    market: str
    player: str
    side: str  # over / under; anytime TD's Yes / No become over / under
    point: float | None
    price: int
    updated: str | None


def parse_props(data: dict, td_point: float = 0.5) -> list[PropOutcome]:
    """One event's player props. Each outcome names the side in `name` and the
    player in `description`."""
    out: list[PropOutcome] = []
    for bm in (data or {}).get("bookmakers") or []:
        for market in bm.get("markets") or []:
            key = market.get("key", "")
            for o in market.get("outcomes") or []:
                name = (o.get("name") or "").lower()
                side = {"over": "over", "under": "under", "yes": "over", "no": "under"}.get(name)
                player = o.get("description")
                price = o.get("price")
                if side is None or not player or price is None:
                    continue
                point = o.get("point")
                if point is None and name in ("yes", "no"):
                    point = td_point
                out.append(PropOutcome(bm.get("key", ""), key, player, side, point, int(price),
                                       market.get("last_update") or bm.get("last_update")))
    return out


def fetch_event_props(
    c: httpx.Client, api_key: str, sport: str, event_id: str, markets: list[str], regions: str = "us"
) -> tuple[list[PropOutcome], Usage]:
    """Player props for one game. Costs 1 credit per prop type that comes
    back, per region; books are free to add."""
    if not api_key:
        raise SourceError("The Odds API key isn't set")
    params = {
        "apiKey": api_key,
        "regions": regions,
        "markets": ",".join(markets),
        "oddsFormat": "american",
        "dateFormat": "iso",
    }
    data, response = get_json(c, "The Odds API", f"{BASE}/{sport}/events/{event_id}/odds", params=params)
    return parse_props(data), usage_from(response)
