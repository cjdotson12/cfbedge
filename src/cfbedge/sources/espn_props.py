"""DraftKings' NFL player prop lines, free from ESPN's core API.

ESPN shows the number (with the line it opened at) but not the price, for
upcoming and finished games alike. Players come as athlete ids, so the two
team rosters are fetched to name them. College games have no props here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from cfbedge.sources.espn import ROOT
from cfbedge.sources.http import SourceError, get_json

CORE = "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl"
DRAFTKINGS = "100"  # ESPN's provider id
MARKETS = {
    "Total Passing Yards (incl. overtime)": "player_pass_yds",
    "Total Rushing Yards (incl. overtime)": "player_rush_yds",
    "Total Receiving Yards (incl. overtime)": "player_reception_yds",
    "Total Receptions (incl. overtime)": "player_receptions",
}
ATHLETE = re.compile(r"/athletes/(\d+)")


@dataclass
class PropLine:
    athlete_id: str
    market: str
    point: float
    open_point: float | None
    updated: str | None


def _target(block) -> float | None:
    try:
        return float(block["target"]["value"])
    except (KeyError, TypeError, ValueError):
        return None


def parse_prop_bets(items: list[dict]) -> list[PropLine]:
    out = []
    for item in items:
        market = MARKETS.get((item.get("type") or {}).get("name", ""))
        m = ATHLETE.search((item.get("athlete") or {}).get("$ref", ""))
        point = _target(item.get("current"))
        if not market or not m or point is None:
            continue
        out.append(PropLine(m.group(1), market, point, _target(item.get("open")), item.get("lastUpdated")))
    return out


def fetch_prop_bets(c: httpx.Client, event_id: str) -> list[PropLine]:
    url = f"{CORE}/events/{event_id}/competitions/{event_id}/odds/{DRAFTKINGS}/propBets"
    items: list[dict] = []
    page = 1
    while True:
        try:
            data, _ = get_json(c, "ESPN", url, params={"limit": 1000, "page": page})
        except SourceError as e:
            if "404" in str(e):
                return []  # no props posted for this game
            raise
        items.extend(data.get("items") or [])
        if page >= (data.get("pageCount") or 1):
            break
        page += 1
    return parse_prop_bets(items)


def parse_roster(data: dict) -> dict[str, tuple[str, str]]:
    """athlete id -> (name, position)"""
    out = {}
    for group in data.get("athletes") or []:
        for a in group.get("items") or []:
            out[str(a.get("id"))] = (a.get("fullName") or a.get("displayName") or "",
                                     (a.get("position") or {}).get("abbreviation", ""))
    return out


def fetch_roster(c: httpx.Client, team_espn_id: str) -> dict[str, tuple[str, str]]:
    data, _ = get_json(c, "ESPN", f"{ROOT}/football/nfl/teams/{team_espn_id}/roster")
    return parse_roster(data)
