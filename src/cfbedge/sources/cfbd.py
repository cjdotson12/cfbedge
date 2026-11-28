"""CollegeFootballData.com: teams, venues, stats, ratings and history.

The free key allows 1,000 calls a month, so everything is fetched a season
at a time (one call returns every team) and a finished season is never
fetched twice. Field names changed from snake_case to camelCase in API v2;
both are read.
"""

from __future__ import annotations

import httpx

from cfbedge.sources.http import SourceError, get_json

BASE = "https://api.collegefootballdata.com"
SIGNUP_URL = "https://collegefootballdata.com/key"


def g(d: dict, *keys, default=None):
    """The first key present, for camelCase and snake_case alike."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


class CFBD:
    def __init__(self, c: httpx.Client, api_key: str, on_call=None):
        if not api_key:
            raise SourceError("The CollegeFootballData key isn't set")
        self.c = c
        self.headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
        self.on_call = on_call

    def get(self, path: str, timeout: float | None = None, **params):
        extra = {"timeout": httpx.Timeout(timeout, connect=10.0)} if timeout else {}
        data, _ = get_json(self.c, "CollegeFootballData", f"{BASE}{path}", params=params, headers=self.headers,
                           **extra)
        if self.on_call:
            self.on_call(path)
        return data

    def teams(self, year: int) -> list[dict]:
        return self.get("/teams/fbs", year=year)

    def venues(self) -> list[dict]:
        return self.get("/venues")

    def games(self, year: int) -> list[dict]:
        return self.get("/games", year=year, seasonType="both", classification="fbs")

    def lines(self, year: int) -> list[dict]:
        return self.get("/lines", year=year, seasonType="both")

    def team_stats(self, year: int) -> list[dict]:
        return self.get("/stats/season", year=year)

    def ppa_teams(self, year: int) -> list[dict]:
        """Season EPA (CFBD calls it PPA) per play for each team's offense and
        defense. Small and fast, unlike the full advanced stats."""
        return self.get("/ppa/teams", year=year)

    def advanced_stats(self, year: int) -> list[dict]:
        # CFBD computes this on request; whole seasons can take minutes or
        # time out on its side, so give it longer than other calls.
        return self.get("/stats/season/advanced", timeout=60, year=year, excludeGarbageTime="true")

    def player_stats(self, year: int) -> list[dict]:
        return self.get("/stats/player/season", timeout=120, year=year)

    def game_players(self, year: int, team: str, season_type: str = "regular") -> list[dict]:
        """Box score player stats for every game a team played: one call."""
        return self.get("/games/players", year=year, team=team, seasonType=season_type)

    def sp(self, year: int) -> list[dict]:
        return self.get("/ratings/sp", year=year)

    def elo(self, year: int) -> list[dict]:
        return self.get("/ratings/elo", year=year)

    def fpi(self, year: int) -> list[dict]:
        return self.get("/ratings/fpi", year=year)

    def talent(self, year: int) -> list[dict]:
        return self.get("/talent", year=year)


def flatten(prefix: str, value, out: dict[str, float]) -> None:
    """Nested numeric stats to dotted names: passingPlays.ppa -> 1.2."""
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out[prefix] = float(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            flatten(f"{prefix}.{k}" if prefix else k, v, out)


# (category, stat type) in a CFBD box score -> player_games column
BOX_STATS = {
    ("passing", "YDS"): "pass_yds", ("passing", "TD"): "pass_td",
    ("rushing", "YDS"): "rush_yds", ("rushing", "TD"): "rush_td",
    ("receiving", "REC"): "rec", ("receiving", "YDS"): "rec_yds", ("receiving", "TD"): "rec_td",
}


def parse_game_players(data: list[dict]) -> list[dict]:
    """Every player in every game of a team's box scores: the team's own
    players and, from the same call, the opponents' (what its defense
    allowed). Team names are CFBD's; game_index orders the games."""
    out = []
    for index, game in enumerate(data or []):
        teams = game.get("teams") or []
        for team in teams:
            opponent = next((t.get("team") for t in teams if t is not team), None)
            players: dict[str, dict] = {}
            for cat in team.get("categories") or []:
                for kind in cat.get("types") or []:
                    col = BOX_STATS.get((cat.get("name"), kind.get("name")))
                    if not col:
                        continue
                    for a in kind.get("athletes") or []:
                        try:
                            value = float(a.get("stat"))
                        except (TypeError, ValueError):
                            continue
                        p = players.setdefault(str(a.get("id") or a.get("name")), {"player": a.get("name", "")})
                        p[col] = value
            for p in players.values():
                if not p["player"] or p["player"].lower() == "team":
                    continue
                out.append({
                    "game_id": str(game.get("id")), "game_index": index, "player": p["player"],
                    "team": team.get("team", ""), "opponent": opponent,
                    "pass_yds": p.get("pass_yds", 0.0), "rush_yds": p.get("rush_yds", 0.0), "rec": p.get("rec", 0.0),
                    "rec_yds": p.get("rec_yds", 0.0), "pass_td": p.get("pass_td", 0.0),
                    "td": p.get("rush_td", 0.0) + p.get("rec_td", 0.0),
                })
    return out
