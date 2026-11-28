"""nflverse: free NFL history with no key and no call limit.

One file (games.csv, about 2 MB) has every game since 1999 with scores,
closing moneylines, spread and total, roof, surface, kickoff temperature and
wind, and the ESPN game id. Team season stats come one file per season.
Team abbreviations are mapped to today's franchise names, so a team's
history stays in one place across relocations (OAK and LV are both the Las
Vegas Raiders).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from cfbedge.sources.http import SourceError, iso

GAMES_URL = "https://github.com/nflverse/nfldata/raw/master/data/games.csv"
TEAM_STATS_URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_team/stats_team_reg_{season}.csv"
PLAYER_WEEK_URL = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{season}.csv"
EASTERN = ZoneInfo("America/New_York")

TEAMS = {
    "ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens", "BUF": "Buffalo Bills",
    "CAR": "Carolina Panthers", "CHI": "Chicago Bears", "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns",
    "DAL": "Dallas Cowboys", "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
    "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAX": "Jacksonville Jaguars", "KC": "Kansas City Chiefs",
    "LV": "Las Vegas Raiders", "OAK": "Las Vegas Raiders", "LAC": "Los Angeles Chargers", "SD": "Los Angeles Chargers",
    "LA": "Los Angeles Rams", "LAR": "Los Angeles Rams", "STL": "Los Angeles Rams", "MIA": "Miami Dolphins",
    "MIN": "Minnesota Vikings", "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants",
    "NYJ": "New York Jets", "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers", "SF": "San Francisco 49ers",
    "SEA": "Seattle Seahawks", "TB": "Tampa Bay Buccaneers", "TEN": "Tennessee Titans", "WAS": "Washington Commanders",
}

SEASON_TYPES = {"REG": "regular", "WC": "postseason", "DIV": "postseason", "CON": "postseason", "SB": "postseason"}
POST_WEEKS = {"WC": 1, "DIV": 2, "CON": 3, "SB": 5}


@dataclass
class NFLGame:
    id: str  # ESPN id when known, else nflverse:<game_id>
    season: int
    week: int
    season_type: str
    start_time: str | None
    home: str
    away: str
    home_points: int | None
    away_points: int | None
    neutral: bool
    division_game: bool
    indoor: bool
    venue: str | None
    home_spread: float | None  # negative = home favored
    total: float | None
    home_ml: int | None
    away_ml: int | None
    temp_f: float | None
    wind_mph: float | None


def _int(v: str) -> int | None:
    try:
        return int(float(v)) if v not in ("", "NA") else None
    except ValueError:
        return None


def _float(v: str) -> float | None:
    try:
        return float(v) if v not in ("", "NA") else None
    except ValueError:
        return None


def _kickoff(day: str, clock: str) -> str | None:
    """nflverse times are US Eastern."""
    if not day:
        return None
    try:
        local = datetime.strptime(f"{day} {clock or '13:00'}", "%Y-%m-%d %H:%M").replace(tzinfo=EASTERN)
    except ValueError:
        return None
    return iso(local)


def parse_games(text: str, seasons: set[int] | None = None) -> list[NFLGame]:
    games = []
    for row in csv.DictReader(io.StringIO(text)):
        season = _int(row.get("season", ""))
        kind = row.get("game_type", "")
        if season is None or kind not in SEASON_TYPES or (seasons and season not in seasons):
            continue
        home, away = TEAMS.get(row.get("home_team", "")), TEAMS.get(row.get("away_team", ""))
        if not home or not away:
            continue
        spread_line = _float(row.get("spread_line", ""))
        espn = row.get("espn", "")
        games.append(
            NFLGame(
                id=espn if espn and espn != "NA" else f"nflverse:{row['game_id']}",
                season=season,
                week=POST_WEEKS.get(kind, _int(row.get("week", "")) or 0),
                season_type=SEASON_TYPES[kind],
                start_time=_kickoff(row.get("gameday", ""), row.get("gametime", "")),
                home=home,
                away=away,
                home_points=_int(row.get("home_score", "")),
                away_points=_int(row.get("away_score", "")),
                neutral=row.get("location") == "Neutral",
                division_game=row.get("div_game") == "1",
                indoor=row.get("roof") in ("dome", "closed"),
                venue=row.get("stadium") or None,
                # nflverse's spread_line is the expected home margin: positive
                # means the home team is favored, the opposite of a home spread.
                home_spread=-spread_line if spread_line is not None else None,
                total=_float(row.get("total_line", "")),
                home_ml=_int(row.get("home_moneyline", "")),
                away_ml=_int(row.get("away_moneyline", "")),
                temp_f=_float(row.get("temp", "")),
                wind_mph=_float(row.get("wind", "")),
            )
        )
    return games


def parse_team_stats(text: str) -> dict[str, dict[str, float]]:
    """Per team: games, offensive EPA per play, turnovers, sacks taken and made."""
    out: dict[str, dict[str, float]] = {}
    for row in csv.DictReader(io.StringIO(text)):
        team = TEAMS.get(row.get("team", ""))
        if not team:
            continue
        get = lambda k: _float(row.get(k, "")) or 0.0  # noqa: E731
        plays = get("attempts") + get("sacks_suffered") + get("carries")
        stats = {
            "games": get("games"),
            "turnovers": get("passing_interceptions") + get("fumbles_lost_total"),
            "sacks": get("def_sacks"),
            "sacks_allowed": get("sacks_suffered"),
            "takeaways": get("def_interceptions") + get("fumble_recovery_opp"),
        }
        if plays:
            stats["off_epa"] = (get("passing_epa") + get("rushing_epa")) / plays
        out[team] = stats
    return out


def _get_text(c: httpx.Client, url: str, what: str) -> str | None:
    try:
        response = c.get(url)
    except httpx.HTTPError as e:
        raise SourceError(f"nflverse {what} could not be downloaded ({type(e).__name__})") from None
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        raise SourceError(f"nflverse {what} returned HTTP {response.status_code}")
    return response.text


def fetch_games(c: httpx.Client) -> str:
    text = _get_text(c, GAMES_URL, "games")
    if text is None:
        raise SourceError("nflverse games file not found")
    return text


def fetch_team_stats(c: httpx.Client, season: int) -> str | None:
    """None when the season's file isn't published yet."""
    return _get_text(c, TEAM_STATS_URL.format(season=season), f"{season} team stats")


@dataclass
class PlayerGame:
    game_id: str
    season: int
    seq: int  # orders a player's games: the week, postseason after week 100
    player: str
    position: str
    team: str
    opponent: str | None
    pass_yds: float
    rush_yds: float
    rec: float
    rec_yds: float
    pass_td: float
    td: float  # rushing plus receiving: what an anytime touchdown bet counts


def parse_player_weeks(text: str) -> list[PlayerGame]:
    out = []
    for row in csv.DictReader(io.StringIO(text)):
        team = TEAMS.get(row.get("team", ""))
        season, week = _int(row.get("season", "")), _int(row.get("week", ""))
        if not team or season is None or week is None or not row.get("player_display_name"):
            continue
        get = lambda k: _float(row.get(k, "")) or 0.0  # noqa: E731
        out.append(PlayerGame(
            game_id=row.get("game_id") or f"{season}_{week}_{team}",
            season=season,
            seq=week + (100 if row.get("season_type") == "POST" else 0),
            player=row["player_display_name"],
            position=row.get("position", ""),
            team=team,
            opponent=TEAMS.get(row.get("opponent_team", "")),
            pass_yds=get("passing_yards"),
            rush_yds=get("rushing_yards"),
            rec=get("receptions"),
            rec_yds=get("receiving_yards"),
            pass_td=get("passing_tds"),
            td=get("rushing_tds") + get("receiving_tds"),
        ))
    return out


def fetch_player_weeks(c: httpx.Client, season: int) -> str | None:
    """Every player's stats in every game of a season (about 5-9 MB). None
    when the season's file isn't published yet."""
    return _get_text(c, PLAYER_WEEK_URL.format(season=season), f"{season} player stats")
