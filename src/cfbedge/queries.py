"""Read models for the TUI and the headless commands."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from statistics import median

from cfbedge.analysis import arbitrage, ev, middles
from cfbedge.analysis.odds_math import Quote
from cfbedge.config import Config
from cfbedge.sources.http import iso, parse_time
from cfbedge.sync import calendar_key, get_meta, season_key

# Every row a pull touches gets that pull's timestamp, so a price is current
# exactly when it was seen by its source's newest pull for the game.
CURRENT_SLACK = timedelta(0)


@dataclass
class WeekRef:
    season: int | None
    season_type: str
    week: int
    label: str
    start: str
    end: str


def weeks(conn: sqlite3.Connection, league: str = "ncaaf") -> list[WeekRef]:
    season = get_meta(conn, season_key(league))
    return [
        WeekRef(season, w["season_type"], w["week"], w["label"], w["start"], w["end"])
        for w in get_meta(conn, calendar_key(league), [])
    ]


def current_week_index(all_weeks: list[WeekRef], now: datetime | None = None) -> int:
    """The week containing now, or the next one; the last week after the season."""
    now_s = iso(now or datetime.now(timezone.utc))
    for i, w in enumerate(all_weeks):
        if w.end >= now_s:
            return i
    return max(0, len(all_weeks) - 1)


GAME_SELECT = (
    "SELECT g.*, w.temp_f, w.wind_mph, w.gust_mph, w.precip_in, w.precip_prob, w.code AS wx_code, "
    "th.abbreviation AS home_abbr, ta.abbreviation AS away_abbr, "
    "th.mascot AS home_mascot, ta.mascot AS away_mascot "
    "FROM games g LEFT JOIN weather w ON w.game_id = g.id "
    "LEFT JOIN teams th ON th.school = g.home LEFT JOIN teams ta ON ta.school = g.away "
)


def game(conn: sqlite3.Connection, game_id: str) -> sqlite3.Row | None:
    return conn.execute(GAME_SELECT + "WHERE g.id = ?", (game_id,)).fetchone()


def games_between(conn: sqlite3.Connection, start: str, end: str, league: str | None = None) -> list[sqlite3.Row]:
    """Games kicking off in a window, for one league or (None) both."""
    return conn.execute(
        GAME_SELECT + "WHERE g.start_time BETWEEN ? AND ? AND g.league = COALESCE(?, g.league) "
        "ORDER BY g.start_time, g.home",
        (start, end, league),
    ).fetchall()


def upcoming_kickoffs(conn: sqlite3.Connection, days: int = 8, league: str | None = None) -> list[datetime]:
    now = datetime.now(timezone.utc)
    rows = conn.execute(
        "SELECT start_time FROM games WHERE start_time BETWEEN ? AND ? AND COALESCE(completed,0)=0 "
        "AND league = COALESCE(?, league)",
        (iso(now - timedelta(hours=3)), iso(now + timedelta(days=days)), league),
    ).fetchall()
    return [t for t in (parse_time(r["start_time"]) for r in rows) if t]


def current_quotes(conn: sqlite3.Connection, game_id: str) -> list[Quote]:
    rows = conn.execute(
        "SELECT * FROM odds_snapshots WHERE game_id=? ORDER BY fetched_at, rowid", (game_id,)
    ).fetchall()
    latest: dict[tuple, sqlite3.Row] = {}
    newest_pull: dict[str, str] = {}
    for r in rows:
        latest[(r["book"], r["market"], r["side"])] = r
        if r["last_seen"] > newest_pull.get(r["source"], ""):
            newest_pull[r["source"]] = r["last_seen"]
    quotes = []
    for r in latest.values():
        cutoff = parse_time(newest_pull[r["source"]]) - CURRENT_SLACK
        seen = parse_time(r["last_seen"])
        # A book missing from its source's latest pull has pulled the line.
        if seen and seen >= cutoff:
            quotes.append(Quote(r["book"], r["market"], r["side"], r["point"], r["price"], r["last_seen"]))
    return quotes


def snapshots(conn: sqlite3.Connection, game_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM odds_snapshots WHERE game_id=? ORDER BY fetched_at, rowid", (game_id,)
    ).fetchall()


def opening(conn: sqlite3.Connection, game_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM opening_lines WHERE game_id=?", (game_id,)).fetchall()


@dataclass
class GameSummary:
    game: sqlite3.Row
    quotes: list[Quote]
    books: int
    spread: float | None  # median home spread
    total: float | None
    best: dict[tuple[str, str], Quote]  # (market, side) -> best price at the consensus line
    age_minutes: float | None
    arbs: list = field(default_factory=list)
    evs: list = field(default_factory=list)
    middles: list = field(default_factory=list)
    big_move: bool = False


def summarize(conn: sqlite3.Connection, game: sqlite3.Row, config: Config) -> GameSummary:
    quotes = current_quotes(conn, game["id"])
    books = len({q.book for q in quotes})
    home_spreads = [q.point for q in quotes if q.market == "spreads" and q.side == "home" and q.point is not None]
    totals = [q.point for q in quotes if q.market == "totals" and q.side == "over" and q.point is not None]
    spread = median(home_spreads) if home_spreads else None
    total = median(totals) if totals else None

    best: dict[tuple[str, str], Quote] = {}
    for q in quotes:
        if q.market == "spreads" and spread is not None:
            want = spread if q.side == "home" else -spread
            if q.point != want:
                continue
        if q.market == "totals" and total is not None and q.point != total:
            continue
        key = (q.market, q.side)
        if key not in best or q.decimal > best[key].decimal:
            best[key] = q

    seen = [parse_time(q.seen) for q in quotes if q.seen]
    age = None
    if seen:
        age = (datetime.now(timezone.utc) - max(t for t in seen if t)).total_seconds() / 60

    s = GameSummary(game, quotes, books, spread, total, best, age)
    if not game["completed"]:
        sharp = set(config.sharp_books)
        s.arbs = arbitrage.find_arbs(game["id"], quotes, config.bankroll)
        s.evs = ev.find_ev(game["id"], quotes, config.ev_threshold, sharp)
        s.middles = middles.find_middles(game["id"], quotes)
    open_home = conn.execute(
        "SELECT point FROM opening_lines WHERE game_id=? AND market='spreads' AND side='home' LIMIT 1",
        (game["id"],),
    ).fetchone()
    first = conn.execute(
        "SELECT point FROM odds_snapshots WHERE game_id=? AND market='spreads' AND side='home' "
        "ORDER BY fetched_at, rowid LIMIT 1",
        (game["id"],),
    ).fetchone()
    start = open_home["point"] if open_home else first["point"] if first else None
    if start is not None and spread is not None and abs(spread - start) >= 1.5:
        s.big_move = True
    return s


def summaries(conn: sqlite3.Connection, games: list[sqlite3.Row], config: Config) -> list[GameSummary]:
    return [summarize(conn, g, config) for g in games]


def upcoming_games(conn: sqlite3.Connection, days: int = 8, league: str | None = None) -> list[sqlite3.Row]:
    now = datetime.now(timezone.utc)
    return games_between(conn, iso(now - timedelta(hours=4)), iso(now + timedelta(days=days)), league)


# ---------------------------------------------------------------- history


def consensus_line(conn: sqlite3.Connection, game_id: str) -> sqlite3.Row | None:
    """The closing line CFBD reports, preferring its consensus row."""
    rows = conn.execute("SELECT * FROM historical_lines WHERE game_id=?", (game_id,)).fetchall()
    if not rows:
        return None
    for preferred in ("consensus", "Bovada", "DraftKings", "ESPN Bet"):
        for r in rows:
            if (r["provider"] or "").lower() == preferred.lower() and r["spread"] is not None:
                return r
    return next((r for r in rows if r["spread"] is not None), rows[0])


@dataclass
class TeamSeason:
    season: int
    wins: int = 0
    losses: int = 0
    ats_w: int = 0
    ats_l: int = 0
    ats_p: int = 0
    over: int = 0
    under: int = 0
    ou_push: int = 0
    cover_margin: list[float] = field(default_factory=list)


def team_history(conn: sqlite3.Connection, team: str) -> list[TeamSeason]:
    games = conn.execute(
        "SELECT * FROM games WHERE (home=? OR away=?) AND completed=1 AND home_points IS NOT NULL "
        "ORDER BY start_time",
        (team, team),
    ).fetchall()
    seasons: dict[int, TeamSeason] = {}
    for g in games:
        s = seasons.setdefault(g["season"], TeamSeason(g["season"]))
        is_home = g["home"] == team
        margin = (g["home_points"] - g["away_points"]) * (1 if is_home else -1)
        if margin > 0:
            s.wins += 1
        elif margin < 0:
            s.losses += 1
        line = consensus_line(conn, g["id"])
        if not line:
            continue
        if line["spread"] is not None:
            team_spread = line["spread"] if is_home else -line["spread"]
            cover = margin + team_spread
            s.cover_margin.append(cover)
            if cover > 0:
                s.ats_w += 1
            elif cover < 0:
                s.ats_l += 1
            else:
                s.ats_p += 1
        if line["total"] is not None:
            points = g["home_points"] + g["away_points"]
            if points > line["total"]:
                s.over += 1
            elif points < line["total"]:
                s.under += 1
            else:
                s.ou_push += 1
    return [seasons[k] for k in sorted(seasons, reverse=True)]


def head_to_head(conn: sqlite3.Connection, a: str, b: str, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM games WHERE ((home=? AND away=?) OR (home=? AND away=?)) AND completed=1 "
        "ORDER BY start_time DESC LIMIT ?",
        (a, b, b, a, limit),
    ).fetchall()


def team_profile(conn: sqlite3.Connection, team: str, season: int) -> dict[str, float]:
    """A handful of comparable numbers for game detail."""
    out: dict[str, float] = {}
    for r in conn.execute("SELECT system, rating FROM ratings WHERE season=? AND team=?", (season, team)):
        out[r["system"]] = r["rating"]
    wanted = {
        ("offense", "ppa"): "off_epa",
        ("defense", "ppa"): "def_epa",
        ("offense", "successRate"): "off_success",
        ("defense", "successRate"): "def_success",
        ("offense", "explosiveness"): "off_explosive",
    }
    for r in conn.execute("SELECT side, stat, value FROM advanced_stats WHERE season=? AND team=?", (season, team)):
        key = wanted.get((r["side"], r["stat"]))
        if key:
            out[key] = r["value"]
    for r in conn.execute(
        "SELECT stat, value FROM team_season_stats WHERE season=? AND team=? AND stat IN "
        "('games','totalYards','turnovers','penaltyYards','sacks','takeaways','sacks_allowed')",
        (season, team),
    ):
        out[r["stat"]] = r["value"]
    # Scoring from completed games works for both leagues with no extra data.
    row = conn.execute(
        """SELECT COUNT(*) AS n,
                  AVG(CASE WHEN home=? THEN home_points ELSE away_points END) AS pf,
                  AVG(CASE WHEN home=? THEN away_points ELSE home_points END) AS pa
           FROM games WHERE season=? AND (home=? OR away=?) AND completed=1 AND home_points IS NOT NULL""",
        (team, team, season, team, team),
    ).fetchone()
    if row["n"]:
        out["ppg"], out["papg"] = row["pf"], row["pa"]
        out["margin"] = row["pf"] - row["pa"]
    return out


def top_players(conn: sqlite3.Connection, team: str, season: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT player, position, category, stat_type, value FROM player_season_stats
           WHERE season=? AND team=? AND (
             (category='passing' AND stat_type='YDS') OR (category='rushing' AND stat_type='YDS') OR
             (category='receiving' AND stat_type='YDS'))
           ORDER BY value DESC LIMIT 6""",
        (season, team),
    ).fetchall()


# ---------------------------------------------------------------- props


def prop_quotes(conn: sqlite3.Connection, game_id: str):
    from cfbedge.analysis.props import PropQuote

    return [
        PropQuote(r["book"], r["market"], r["player"], r["side"], r["point"], r["price"],
                  r["updated"] or r["fetched_at"], r["open_point"], r["team"])
        for r in conn.execute("SELECT * FROM prop_quotes WHERE game_id=?", (game_id,))
    ]


def props_pulled(conn: sqlite3.Connection, game_id: str) -> dict[str, str]:
    """When each source's props for a game were last fetched."""
    return {r["source"]: r["at"] for r in conn.execute(
        "SELECT source, MAX(fetched_at) AS at FROM prop_quotes WHERE game_id=? GROUP BY source", (game_id,))}


def player_logs(conn: sqlite3.Connection, game: sqlite3.Row, players: list[str]) -> dict[str, list[dict]]:
    """Game-by-game stats this season, keyed by player_key, for the players
    named in a game's props and everyone on its two teams. A player traded
    mid-season keeps his games for the old team; two players who share a name
    are told apart by position."""
    from cfbedge.analysis.props import player_key

    keys = sorted({player_key(p) for p in players})
    teams = (game["home"], game["away"])
    marks = ",".join("?" * len(keys)) or "''"
    rows = conn.execute(
        f"""SELECT p.*, g.home, g.away FROM player_games p LEFT JOIN games g ON g.id = p.game_id
            WHERE p.league=? AND p.season=? AND (p.team IN (?, ?) OR p.player_key IN ({marks}))""",
        (game["league"], game["season"], *teams, *keys),
    ).fetchall()
    grouped: dict[str, list[dict]] = {}
    for r in rows:
        grouped.setdefault(r["player_key"], []).append(dict(r))
    out = {}
    for key, games in grouped.items():
        games.sort(key=lambda r: -(r["seq"] or 0))
        here = [r for r in games if r["team"] in teams]
        if not here:
            continue
        position = here[0]["position"]
        out[key] = [r for r in games if not position or not r["position"] or r["position"] == position]
    return out


# ---------------------------------------------------------------- storage


@dataclass
class StoredKind:
    label: str
    rows: int
    cfb: int | None  # None: shared by both leagues
    nfl: int | None
    seasons: str
    size: int | None  # bytes on disk, tables plus their indexes


# (label, tables, how to find each row's league and season)
_GAME = "JOIN games g ON g.id = t.game_id"
_KINDS = [
    ("Games and scores", "games", "", "t.league", "t.season"),
    ("Odds price changes", "odds_snapshots", _GAME, "g.league", "g.season"),
    ("Opening lines", "opening_lines", _GAME, "g.league", "g.season"),
    ("Closing lines (history)", "historical_lines", _GAME, "g.league", "g.season"),
    ("Player props", "prop_quotes", _GAME, "g.league", "g.season"),
    ("Player game logs", "player_games", "", "t.league", "t.season"),
    ("Player season stats", "player_season_stats", "", "'ncaaf'", "t.season"),
    ("Team season stats", "team_season_stats", "LEFT JOIN teams tm ON tm.school = t.team",
     "COALESCE(tm.league, 'ncaaf')", "t.season"),
    ("Advanced team stats", "advanced_stats", "LEFT JOIN teams tm ON tm.school = t.team",
     "COALESCE(tm.league, 'ncaaf')", "t.season"),
    ("Ratings (SP+, Elo, FPI, talent)", "ratings", "", "'ncaaf'", "t.season"),
    ("Kickoff weather", "weather", _GAME, "g.league", "g.season"),
]
_REFERENCE = ("teams", "team_aliases", "venues", "geo_cache")


def table_sizes(conn: sqlite3.Connection) -> dict[str, int]:
    """Bytes per table, counting its indexes. Empty when SQLite was built
    without the dbstat table."""
    try:
        rows = conn.execute(
            "SELECT m.tbl_name AS name, SUM(s.pgsize) AS bytes FROM dbstat s "
            "JOIN sqlite_master m ON m.name = s.name GROUP BY m.tbl_name").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {r["name"]: r["bytes"] for r in rows}


def storage_summary(conn: sqlite3.Connection) -> list[StoredKind]:
    sizes = table_sizes(conn)
    out = []
    for label, table, join, league, season in _KINDS:
        by_league = {r[0]: (r[1], r[2], r[3]) for r in conn.execute(
            f"SELECT {league}, COUNT(*), MIN({season}), MAX({season}) FROM {table} t {join} GROUP BY 1")}
        total = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        lo = min((v[1] for v in by_league.values() if v[1]), default=None)
        hi = max((v[2] for v in by_league.values() if v[2]), default=None)
        out.append(StoredKind(
            label, total,
            by_league.get("ncaaf", (0,))[0],
            by_league.get("nfl", (0,))[0],
            (f"{lo}" if lo == hi else f"{lo}–{hi}") if lo else "",
            sizes.get(table) if sizes else None,
        ))
    ref = sum(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _REFERENCE)
    out.append(StoredKind("Teams, names and venues", ref, None, None, "",
                          sum(sizes.get(t, 0) for t in _REFERENCE) if sizes else None))
    return out


# ---------------------------------------------------------------- defense vs props

_STATS = {"pass_yds", "rush_yds", "rec", "rec_yds", "td"}


def defense_log(conn: sqlite3.Connection, league: str, season: int, defense: str, stat: str,
                position: str | None = None) -> list[dict]:
    """What a defense allowed in each game this season, latest first: the
    offense it faced, that offense's total, and the best single player at
    one position (any position when None)."""
    if stat not in _STATS:
        return []
    rows = conn.execute(
        f"""SELECT game_id, MAX(seq) AS seq, team AS offense, SUM({stat}) AS total,
                   MAX(CASE WHEN ? IS NULL OR position = ? THEN {stat} END) AS top
            FROM player_games WHERE league=? AND season=? AND opponent=?
            GROUP BY game_id, team ORDER BY seq DESC""",
        (position, position, league, season, defense),
    ).fetchall()
    return [dict(r) for r in rows]


def defense_rank(conn: sqlite3.Connection, league: str, season: int, defense: str, stat: str,
                 min_teams: int = 20) -> tuple[int, int, float] | None:
    """(rank, teams ranked, average allowed per game), most allowed first.
    None when too few defenses are stored to rank (college stores only the
    teams whose props were opened)."""
    if stat not in _STATS:
        return None
    rows = conn.execute(
        f"""SELECT opponent, AVG(total) AS avg FROM (
                SELECT opponent, game_id, SUM({stat}) AS total FROM player_games
                WHERE league=? AND season=? AND opponent IS NOT NULL GROUP BY opponent, game_id)
            GROUP BY opponent HAVING COUNT(*) >= 3 ORDER BY avg DESC""",
        (league, season),
    ).fetchall()
    order = [r["opponent"] for r in rows]
    if len(order) < min_teams or defense not in order:
        return None
    return order.index(defense) + 1, len(order), rows[order.index(defense)]["avg"]
