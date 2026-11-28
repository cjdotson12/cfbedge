"""Pull data from each source into the database.

Each function opens its own HTTP client and database connection so it can
run from a TUI worker thread or a headless command alike, and returns a short
summary the caller can show.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from cfbedge import db, leagues
from cfbedge.config import Config
from cfbedge.sources import cfbd as cfbd_source
from cfbedge.sources import espn, nflverse, odds_api, weather
from cfbedge.sources.http import SourceError, client, iso, now_iso, parse_time
from cfbedge.teams import TeamMatcher, add_alias, normalize

# Kickoffs from different sources disagree by minutes, sometimes by a
# reschedule; anything within this window with the same teams is one game.
MATCH_WINDOW = timedelta(hours=36)


@dataclass
class Result:
    source: str
    ok: bool = True
    message: str = ""
    details: dict = field(default_factory=dict)


# ---------------------------------------------------------------- helpers


def record_prices(conn: sqlite3.Connection, game_id: str, prices, source: str, at: str) -> int:
    """Store prices, inserting only changes. Returns how many rows changed."""
    changed = 0
    for book, market, side, point, price, updated in prices:
        row = conn.execute(
            "SELECT rowid, point, price FROM odds_snapshots WHERE game_id=? AND book=? AND market=? AND side=? "
            "ORDER BY fetched_at DESC, rowid DESC LIMIT 1",
            (game_id, book, market, side),
        ).fetchone()
        if row and row["price"] == price and row["point"] == point:
            conn.execute("UPDATE odds_snapshots SET last_seen=?, source=? WHERE rowid=?", (at, source, row["rowid"]))
        else:
            conn.execute(
                "INSERT INTO odds_snapshots (game_id, book, market, side, point, price, book_updated, "
                "fetched_at, last_seen, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (game_id, book, market, side, point, price, updated, at, at, source),
            )
            changed += 1
    return changed


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))


def get_meta(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def calendar_key(league: str) -> str:
    return f"calendar:{league}"


def season_key(league: str) -> str:
    return f"calendar_season:{league}"


def week_for(calendar: list[dict], start: str | None) -> tuple[str | None, int | None]:
    t = parse_time(start)
    if not t:
        return None, None
    for w in calendar:
        if w["start"] <= iso(t) <= w["end"]:
            return w["season_type"], w["week"]
    return None, None


def upsert_espn_game(conn: sqlite3.Connection, g: espn.Game, league: str = "ncaaf") -> None:
    for team in (g.home, g.away):
        conn.execute(
            "INSERT INTO teams (school, league, espn_id, mascot, abbreviation, conference, color) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(school) DO UPDATE SET espn_id=excluded.espn_id, mascot=COALESCE(teams.mascot, excluded.mascot), "
            "abbreviation=COALESCE(teams.abbreviation, excluded.abbreviation), "
            "conference=COALESCE(excluded.conference, teams.conference), color=COALESCE(teams.color, excluded.color)",
            (team.school, league, team.espn_id, team.mascot, team.abbreviation, team.conference, team.color),
        )
        for alias in (team.school, team.display_name, team.short_name):
            add_alias(conn, alias, team.school, league)
    conn.execute(
        """INSERT INTO games (id, league, season, week, season_type, start_time, home, away, home_conf, away_conf,
               neutral, conference_game, venue, city, state, indoor, home_points, away_points, status, completed)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET league=excluded.league, season=excluded.season, week=excluded.week,
               season_type=excluded.season_type, start_time=excluded.start_time, home=excluded.home,
               away=excluded.away, home_conf=COALESCE(excluded.home_conf, games.home_conf),
               away_conf=COALESCE(excluded.away_conf, games.away_conf), neutral=excluded.neutral,
               conference_game=excluded.conference_game, venue=excluded.venue, city=excluded.city,
               state=excluded.state, indoor=excluded.indoor,
               home_points=COALESCE(excluded.home_points, games.home_points),
               away_points=COALESCE(excluded.away_points, games.away_points),
               status=excluded.status, completed=excluded.completed""",
        (g.id, league, g.season, g.week, g.season_type, g.start_time, g.home.school, g.away.school,
         g.home.conference, g.away.conference, int(g.neutral), int(g.conference_game), g.venue, g.city,
         g.state, None if g.indoor is None else int(g.indoor), g.home_points, g.away_points, g.status,
         int(g.completed)),
    )


# ---------------------------------------------------------------- ESPN


def sync_schedule(
    db_path: Path | None = None,
    season: int | None = None,
    week: int | None = None,
    season_type: str | None = None,
    http: httpx.Client | None = None,
    league: str = "ncaaf",
) -> Result:
    """One week's slate (the current one by default), scores and ESPN's book
    line. Free and unmetered."""
    own = http is None
    http = http or client()
    try:
        data = espn.fetch_scoreboard(http, season, week, season_type, leagues.get(league))
    except SourceError as e:
        return Result(f"espn:{league}", False, str(e))
    finally:
        if own:
            http.close()
    return store_scoreboard(db_path, data, league)


def store_scoreboard(db_path: Path | None, data: dict, league: str = "ncaaf") -> Result:
    games = espn.parse_scoreboard(data, league)
    calendar = espn.parse_calendar(data)
    at = now_iso()
    priced = 0
    with db.connect(db_path) as conn:
        if calendar:
            season = (data.get("season") or {}).get("year")
            set_meta(conn, calendar_key(league), [w.__dict__ for w in calendar])
            if season:
                set_meta(conn, season_key(league), season)
        for g in games:
            upsert_espn_game(conn, g, league)
            if g.prices and not g.completed:
                record_prices(
                    conn, g.id, [(p.book, p.market, p.side, p.point, p.price, None) for p in g.prices], "espn", at
                )
                priced += 1
            for p in g.opening:
                conn.execute(
                    "INSERT OR IGNORE INTO opening_lines (game_id, book, market, side, point, price) VALUES (?,?,?,?,?,?)",
                    (g.id, p.book, p.market, p.side, p.point, p.price),
                )
        week_label = f"{games[0].season_type} week {games[0].week}" if games else "no games"
        db.log_sync(conn, f"espn:{league}", at, f"{len(games)} games, {week_label}")
    return Result(f"espn:{league}", True, f"{len(games)} {leagues.name(league)} games ({priced} with odds)",
                  {"games": len(games)})


# ---------------------------------------------------------------- The Odds API


def match_event(
    conn: sqlite3.Connection, matcher: TeamMatcher, event: odds_api.Event, league: str = "ncaaf"
) -> tuple[str | None, bool]:
    """The stored game an Odds API event is, and whether home/away are swapped."""
    row = conn.execute("SELECT id FROM games WHERE odds_id=?", (event.id,)).fetchone()
    home, away = matcher.resolve(event.home_team), matcher.resolve(event.away_team)
    if row:
        game = conn.execute("SELECT home FROM games WHERE id=?", (row["id"],)).fetchone()
        return row["id"], bool(home and game["home"] != home)
    if not home or not away:
        return None, False
    kickoff = parse_time(event.commence_time)
    if not kickoff:
        return None, False
    lo, hi = iso(kickoff - MATCH_WINDOW), iso(kickoff + MATCH_WINDOW)
    candidates = conn.execute(
        "SELECT id, home, away FROM games WHERE league=? AND start_time BETWEEN ? AND ? AND "
        "((home=? AND away=?) OR (home=? AND away=?))",
        (league, lo, hi, home, away, away, home),
    ).fetchall()
    if not candidates:
        return None, False
    game = candidates[0]
    return game["id"], game["home"] != home


def store_odds(
    db_path: Path | None,
    events: list[odds_api.Event],
    usage: odds_api.Usage,
    cost: int,
    league: str = "ncaaf",
) -> Result:
    at = now_iso()
    flip = {"home": "away", "away": "home"}
    matched = created = changed = 0
    with db.connect(db_path) as conn:
        matcher = TeamMatcher.from_db(conn, league)
        calendar = get_meta(conn, calendar_key(league), [])
        season = get_meta(conn, season_key(league))
        for event in events:
            game_id, swapped = match_event(conn, matcher, event, league)
            if game_id is None:
                # Not on ESPN's slate (an FCS opponent, or not synced yet):
                # keep it under its own id so the odds still show.
                game_id = f"odds:{event.id}"
                season_type, week = week_for(calendar, event.commence_time)
                home = matcher.resolve(event.home_team) or event.home_team
                away = matcher.resolve(event.away_team) or event.away_team
                conn.execute(
                    "INSERT OR IGNORE INTO games (id, league, odds_id, season, week, season_type, start_time, home, "
                    "away, status) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (game_id, league, event.id, season, week, season_type, event.commence_time, home, away,
                     "Scheduled"),
                )
                swapped = False
                created += 1
            else:
                conn.execute("UPDATE games SET odds_id=? WHERE id=? AND odds_id IS NULL", (event.id, game_id))
                matched += 1
            prices = []
            for o in event.outcomes:
                side = flip.get(o.side, o.side) if swapped else o.side
                prices.append((o.book, o.market, side, o.point, o.price, o.updated))
            changed += record_prices(conn, game_id, prices, "oddsapi", at)
        db.log_usage(conn, "oddsapi", at, f"odds:{league}", usage.last_cost if usage.last_cost is not None else cost,
                     usage.remaining, usage.used)
        if usage.remaining is not None:
            set_meta(conn, "oddsapi_remaining", usage.remaining)
            set_meta(conn, "oddsapi_used", usage.used)
            set_meta(conn, "oddsapi_checked_at", at)
        db.log_sync(conn, f"oddsapi:{league}", at, f"{len(events)} events, {changed} price changes")
    return Result(
        f"oddsapi:{league}",
        True,
        f"{len(events)} {leagues.name(league)} games, {matched} matched, {changed} price changes, "
        f"{usage.remaining if usage.remaining is not None else '?'} credits left",
        {"events": len(events), "matched": matched, "created": created, "remaining": usage.remaining},
    )


def sync_odds(
    config: Config, db_path: Path | None = None, http: httpx.Client | None = None, league: str = "ncaaf"
) -> Result:
    own = http is None
    http = http or client()
    try:
        events, usage = odds_api.fetch_odds(
            http, config.odds_api_key, config.regions, config.markets, leagues.get(league).odds_sport
        )
    except SourceError as e:
        return Result(f"oddsapi:{league}", False, str(e))
    finally:
        if own:
            http.close()
    return store_odds(db_path, events, usage, config.refresh_cost, league)


def check_credits(config: Config, db_path: Path | None = None) -> Result:
    """Reads the remaining credit count from the free /events endpoint."""
    with client() as http:
        try:
            _, usage = odds_api.fetch_events(http, config.odds_api_key)
        except SourceError as e:
            return Result("oddsapi", False, str(e))
    with db.connect(db_path) as conn:
        if usage.remaining is not None:
            set_meta(conn, "oddsapi_remaining", usage.remaining)
            set_meta(conn, "oddsapi_used", usage.used)
            set_meta(conn, "oddsapi_checked_at", now_iso())
    return Result("oddsapi", True, f"{usage.remaining} credits left", {"remaining": usage.remaining})


# ---------------------------------------------------------------- nflverse


def sync_nfl_history(db_path: Path | None = None, seasons: list[int] | None = None) -> Result:
    """NFL games, closing lines and kickoff weather from nflverse (one ~2 MB
    download covers every season), plus team season stats. Free, no key."""
    wanted = set(seasons) if seasons else None
    with client() as http:
        try:
            games = nflverse.parse_games(nflverse.fetch_games(http), wanted)
            years = sorted(wanted or {g.season for g in games})
            team_stats = {y: nflverse.fetch_team_stats(http, y) for y in years}
        except SourceError as e:
            return Result("nflverse", False, str(e))
    at = now_iso()
    with db.connect(db_path) as conn:
        for name in set(nflverse.TEAMS.values()):
            conn.execute("INSERT OR IGNORE INTO teams (school, league) VALUES (?, 'nfl')", (name,))
            add_alias(conn, name, name, "nfl")
        for abbr, name in nflverse.TEAMS.items():
            conn.execute("UPDATE teams SET abbreviation=COALESCE(abbreviation, ?) WHERE school=?", (abbr, name))
        lines = 0
        for g in games:
            done = g.home_points is not None and g.away_points is not None
            conn.execute(
                """INSERT INTO games (id, league, season, week, season_type, start_time, home, away, neutral,
                       conference_game, venue, indoor, home_points, away_points, status, completed)
                   VALUES (?, 'nfl', ?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET league='nfl',
                       home_points=COALESCE(excluded.home_points, games.home_points),
                       away_points=COALESCE(excluded.away_points, games.away_points),
                       indoor=COALESCE(games.indoor, excluded.indoor),
                       completed=MAX(games.completed, excluded.completed)""",
                (g.id, g.season, g.week, g.season_type, g.start_time, g.home, g.away, int(g.neutral),
                 int(g.division_game), g.venue, int(g.indoor), g.home_points, g.away_points,
                 "Final" if done else "", int(done)),
            )
            if g.home_spread is not None or g.total is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO historical_lines (game_id, provider, spread, total, home_ml, away_ml) "
                    "VALUES (?, 'consensus', ?, ?, ?, ?)",
                    (g.id, g.home_spread, g.total, g.home_ml, g.away_ml),
                )
                lines += 1
            if done and not g.indoor and g.temp_f is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO weather (game_id, temp_f, wind_mph, source, fetched_at) "
                    "VALUES (?, ?, ?, 'nflverse', ?)",
                    (g.id, g.temp_f, g.wind_mph, at),
                )
        stat_rows = 0
        for year, text in team_stats.items():
            if not text:
                continue
            for team, stats in nflverse.parse_team_stats(text).items():
                for stat, value in stats.items():
                    if stat == "off_epa":
                        conn.execute("INSERT OR REPLACE INTO advanced_stats VALUES (?, ?, 'offense', 'ppa', ?)",
                                     (year, team, value))
                    else:
                        conn.execute("INSERT OR REPLACE INTO team_season_stats VALUES (?, ?, ?, ?)",
                                     (year, team, stat, value))
                    stat_rows += 1
        span = f"{years[0]}–{years[-1]}" if years else "none"
        db.log_sync(conn, "nflverse", at, f"{span}: {len(games)} games, {lines} lines")
    return Result("nflverse", True, f"{span}: {len(games)} games, {lines} lines, {stat_rows} team stats",
                  {"games": len(games), "lines": lines})


# ---------------------------------------------------------------- weather


def venue_coords(conn: sqlite3.Connection, http: httpx.Client, game: sqlite3.Row) -> tuple[float, float] | None:
    if game["venue_id"] is not None:
        v = conn.execute("SELECT lat, lon FROM venues WHERE id=?", (game["venue_id"],)).fetchone()
        if v and v["lat"] is not None:
            return v["lat"], v["lon"]
    if game["venue"]:
        target = normalize(game["venue"])
        for v in conn.execute("SELECT name, lat, lon FROM venues WHERE lat IS NOT NULL"):
            if normalize(v["name"] or "") == target:
                return v["lat"], v["lon"]
    if not game["city"]:
        return None
    cached = conn.execute(
        "SELECT lat, lon FROM geo_cache WHERE city=? AND state=?", (game["city"], game["state"] or "")
    ).fetchone()
    if cached:
        return (cached["lat"], cached["lon"]) if cached["lat"] is not None else None
    found = weather.geocode(http, game["city"], game["state"])
    conn.execute(
        "INSERT OR REPLACE INTO geo_cache (city, state, lat, lon) VALUES (?,?,?,?)",
        (game["city"], game["state"] or "", found[0] if found else None, found[1] if found else None),
    )
    return found


def sync_weather(
    db_path: Path | None = None,
    season: int | None = None,
    days_ahead: int = weather.FORECAST_DAYS,
    max_age_hours: float = 3.0,
    league: str | None = None,
) -> Result:
    """Kickoff weather for upcoming outdoor games, or for a whole past season
    when `season` is given (archive data, fetched once)."""
    now = datetime.now(timezone.utc)
    done = failed = 0
    with db.connect(db_path) as conn, client() as http:
        if season:
            games = conn.execute(
                "SELECT g.* FROM games g LEFT JOIN weather w ON w.game_id=g.id "
                "WHERE g.season=? AND g.start_time IS NOT NULL AND COALESCE(g.indoor,0)=0 AND w.game_id IS NULL "
                "AND g.league = COALESCE(?, g.league)",
                (season, league),
            ).fetchall()
        else:
            games = conn.execute(
                "SELECT g.*, w.fetched_at AS wx_at FROM games g LEFT JOIN weather w ON w.game_id=g.id "
                "WHERE g.start_time BETWEEN ? AND ? AND COALESCE(g.indoor,0)=0 AND COALESCE(g.completed,0)=0",
                (iso(now - timedelta(hours=4)), iso(now + timedelta(days=days_ahead))),
            ).fetchall()
            stale = iso(now - timedelta(hours=max_age_hours))
            games = [g for g in games if not g["wx_at"] or g["wx_at"] < stale]
        for g in games:
            try:
                coords = venue_coords(conn, http, g)
                kickoff = parse_time(g["start_time"])
                if not coords or not kickoff:
                    continue
                cond = weather.kickoff_conditions(http, coords[0], coords[1], kickoff)
            except SourceError:
                failed += 1
                if failed >= 5:
                    break
                continue
            if cond is None:
                continue
            conn.execute(
                "INSERT OR REPLACE INTO weather (game_id, temp_f, wind_mph, gust_mph, precip_in, precip_prob, code, "
                "source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (g["id"], cond.temp_f, cond.wind_mph, cond.gust_mph, cond.precip_in, cond.precip_prob, cond.code,
                 "archive" if season else "forecast", now_iso()),
            )
            done += 1
        db.log_sync(conn, "weather", now_iso(), f"{done} games updated")
    ok = failed < 5
    return Result("weather", ok, f"{done} games updated" + (f", {failed} failed" if failed else ""))


# ---------------------------------------------------------------- CFBD


def _cfbd(config: Config, http: httpx.Client, db_path: Path | None) -> cfbd_source.CFBD:
    def on_call(path: str) -> None:
        with db.connect(db_path) as conn:
            db.log_usage(conn, "cfbd", now_iso(), path, 1)

    return cfbd_source.CFBD(http, config.cfbd_api_key, on_call=on_call)


def cfbd_calls_this_month(conn: sqlite3.Connection) -> int:
    start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute(
        "SELECT COALESCE(SUM(cost),0) AS n FROM api_usage WHERE source='cfbd' AND at >= ?", (iso(start),)
    ).fetchone()
    return int(row["n"])


def sync_reference(config: Config, year: int, db_path: Path | None = None) -> Result:
    """FBS teams (with aliases and conferences) and venues with coordinates."""
    g = cfbd_source.g
    with client() as http:
        try:
            api = _cfbd(config, http, db_path)
            teams = api.teams(year)
            venues = api.venues()
        except SourceError as e:
            return Result("cfbd", False, str(e))
    with db.connect(db_path) as conn:
        for v in venues:
            loc = v.get("location") or {}
            lat = g(v, "latitude", default=loc.get("y") if isinstance(loc, dict) else None)
            lon = g(v, "longitude", default=loc.get("x") if isinstance(loc, dict) else None)
            conn.execute(
                "INSERT OR REPLACE INTO venues (id, name, city, state, lat, lon, elevation, dome, grass, timezone) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (v.get("id"), v.get("name"), v.get("city"), v.get("state"), lat, lon,
                 _float(v.get("elevation")), int(bool(v.get("dome"))), int(bool(v.get("grass"))), v.get("timezone")),
            )
        for t in teams:
            school = t.get("school")
            if not school:
                continue
            conn.execute(
                "INSERT INTO teams (school, cfbd_id, mascot, abbreviation, conference, classification, color) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(school) DO UPDATE SET cfbd_id=excluded.cfbd_id, "
                "mascot=excluded.mascot, abbreviation=excluded.abbreviation, conference=excluded.conference, "
                "classification=excluded.classification, color=COALESCE(teams.color, excluded.color)",
                (school, t.get("id"), t.get("mascot"), t.get("abbreviation"), t.get("conference"),
                 t.get("classification"), t.get("color")),
            )
            add_alias(conn, school, school)
            if t.get("mascot"):
                add_alias(conn, f"{school} {t['mascot']}", school)
            for alt in g(t, "alternateNames", "alt_names", default=[]) or []:
                if alt and len(alt) > 4:  # short abbreviations collide between schools
                    add_alias(conn, alt, school)
        db.log_sync(conn, "cfbd", now_iso(), f"{len(teams)} teams, {len(venues)} venues")
    return Result("cfbd", True, f"{len(teams)} teams, {len(venues)} venues")


def _float(v) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


SEASON_PARTS = ("games", "lines", "team_stats", "ppa", "advanced", "players", "ratings")
# Nice to have: success rate and explosiveness. CFBD often times out on whole
# seasons of these, and EPA already comes from "ppa", so a failure here is
# noted and the rest of the season still loads.
OPTIONAL_PARTS = {"advanced"}


def sync_season(
    config: Config,
    year: int,
    db_path: Path | None = None,
    parts: tuple[str, ...] = SEASON_PARTS,
    force: bool = False,
) -> Result:
    """One season of CFBD data. A finished season is fetched once and then
    skipped, which keeps a 12-season backfill around 100 of the 1,000 free
    monthly calls."""
    g = cfbd_source.g
    with db.connect(db_path) as conn:
        done = set(get_meta(conn, f"cfbd_done_{year}", []))
        current = get_meta(conn, season_key("ncaaf")) or datetime.now().year
    todo = [p for p in parts if force or p not in done]
    if not todo:
        return Result("cfbd", True, f"{year}: already complete")
    fetched: dict[str, list] = {}
    skipped: list[str] = []
    message = ""
    with client() as http:
        api = _cfbd(config, http, db_path)
        for part in todo:
            try:
                if part == "games":
                    fetched["games"] = api.games(year)
                elif part == "lines":
                    fetched["lines"] = api.lines(year)
                elif part == "team_stats":
                    fetched["team_stats"] = api.team_stats(year)
                elif part == "ppa":
                    fetched["ppa"] = api.ppa_teams(year)
                elif part == "advanced":
                    fetched["advanced"] = api.advanced_stats(year)
                elif part == "players":
                    fetched["players"] = api.player_stats(year)
                elif part == "ratings":
                    fetched["ratings"] = [("sp", api.sp(year)), ("elo", api.elo(year)),
                                          ("fpi", api.fpi(year)), ("talent", api.talent(year))]
            except SourceError as e:
                if part in OPTIONAL_PARTS:
                    skipped.append(part)
                    continue
                # Keep whatever arrived before the failure; the next run resumes here.
                message = str(e)
                break

    counts: dict[str, int] = {}
    with db.connect(db_path) as conn:
        for row in fetched.get("games", []):
            gid = str(row.get("id"))
            start = iso(parse_time(g(row, "startDate", "start_date")))
            home, away = g(row, "homeTeam", "home_team"), g(row, "awayTeam", "away_team")
            conn.execute(
                """INSERT INTO games (id, season, week, season_type, start_time, home, away, home_conf, away_conf,
                       neutral, conference_game, venue, venue_id, home_points, away_points, status, completed)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET venue_id=excluded.venue_id,
                       home_conf=COALESCE(excluded.home_conf, games.home_conf),
                       away_conf=COALESCE(excluded.away_conf, games.away_conf),
                       home_points=COALESCE(excluded.home_points, games.home_points),
                       away_points=COALESCE(excluded.away_points, games.away_points),
                       completed=MAX(games.completed, excluded.completed)""",
                (gid, g(row, "season"), g(row, "week"), g(row, "seasonType", "season_type"), start, home, away,
                 g(row, "homeConference", "home_conference"), g(row, "awayConference", "away_conference"),
                 int(bool(g(row, "neutralSite", "neutral_site"))), int(bool(g(row, "conferenceGame", "conference_game"))),
                 g(row, "venue"), g(row, "venueId", "venue_id"), g(row, "homePoints", "home_points"),
                 g(row, "awayPoints", "away_points"), "Final" if g(row, "completed") else "",
                 int(bool(g(row, "completed")))),
            )
        counts["games"] = len(fetched.get("games", []))

        n = 0
        for row in fetched.get("lines", []):
            gid = str(row.get("id"))
            # Lines can arrive for games the games call skipped (FCS opponents).
            conn.execute(
                "INSERT OR IGNORE INTO games (id, season, week, season_type, start_time, home, away, home_points, "
                "away_points, completed) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (gid, g(row, "season"), g(row, "week"), g(row, "seasonType", "season_type"),
                 iso(parse_time(g(row, "startDate", "start_date"))), g(row, "homeTeam", "home_team"),
                 g(row, "awayTeam", "away_team"), g(row, "homeScore", "home_score"),
                 g(row, "awayScore", "away_score"), int(g(row, "homeScore", "home_score") is not None)),
            )
            for line in row.get("lines") or []:
                conn.execute(
                    "INSERT OR REPLACE INTO historical_lines (game_id, provider, spread, spread_open, total, "
                    "total_open, home_ml, away_ml) VALUES (?,?,?,?,?,?,?,?)",
                    (gid, line.get("provider"), _float(line.get("spread")),
                     _float(g(line, "spreadOpen", "spread_open")), _float(g(line, "overUnder", "over_under")),
                     _float(g(line, "overUnderOpen", "over_under_open")),
                     g(line, "homeMoneyline", "home_moneyline"), g(line, "awayMoneyline", "away_moneyline")),
                )
                n += 1
        counts["lines"] = n

        rows = [(year, r.get("team"), g(r, "statName", "stat_name"), _float(g(r, "statValue", "stat_value")))
                for r in fetched.get("team_stats", [])]
        conn.executemany("INSERT OR REPLACE INTO team_season_stats VALUES (?,?,?,?)", rows)
        counts["team_stats"] = len(rows)

        rows = []
        for r in fetched.get("ppa", []):
            for side in ("offense", "defense"):
                value = _float((r.get(side) or {}).get("overall"))
                if value is not None:
                    rows.append((year, r.get("team"), side, "ppa", value))
        conn.executemany("INSERT OR REPLACE INTO advanced_stats VALUES (?,?,?,?,?)", rows)
        counts["ppa"] = len(rows)

        rows = []
        for r in fetched.get("advanced", []):
            for side in ("offense", "defense"):
                flat: dict[str, float] = {}
                cfbd_source.flatten("", r.get(side) or {}, flat)
                rows += [(year, r.get("team"), side, k, v) for k, v in flat.items()]
        conn.executemany("INSERT OR REPLACE INTO advanced_stats VALUES (?,?,?,?,?)", rows)
        counts["advanced"] = len(rows)

        rows = []
        for r in fetched.get("players", []):
            value = _float(r.get("stat"))
            if value is None:
                continue
            rows.append((year, str(g(r, "playerId", "player_id")), r.get("player"), r.get("position"),
                         r.get("team"), r.get("category"), g(r, "statType", "stat_type"), value))
        conn.executemany("INSERT OR REPLACE INTO player_season_stats VALUES (?,?,?,?,?,?,?,?)", rows)
        counts["players"] = len(rows)

        rows = []
        for system, data in fetched.get("ratings", []):
            for r in data or []:
                team = r.get("team") or r.get("school")
                if system == "sp":
                    rows.append((year, team, "sp", _float(r.get("rating"))))
                    rows.append((year, team, "sp_off", _float((r.get("offense") or {}).get("rating"))))
                    rows.append((year, team, "sp_def", _float((r.get("defense") or {}).get("rating"))))
                elif system == "elo":
                    rows.append((year, team, "elo", _float(r.get("elo"))))
                elif system == "fpi":
                    rows.append((year, team, "fpi", _float(r.get("fpi"))))
                elif system == "talent":
                    rows.append((year, team, "talent", _float(r.get("talent"))))
        conn.executemany("INSERT OR REPLACE INTO ratings VALUES (?,?,?,?)",
                         [r for r in rows if r[1] and r[3] is not None])
        counts["ratings"] = len(rows)

        # Only a finished season is final; the current one is refetched.
        if year < int(current):
            set_meta(conn, f"cfbd_done_{year}", sorted(done | set(fetched)))
        summary = f"{year}: " + (", ".join(f"{k} {v}" for k, v in counts.items() if k in fetched) or "nothing new")
        if skipped:
            summary += ("; CFBD's success-rate and explosiveness stats timed out, so they were skipped "
                        "(EPA still loaded)")
        db.log_sync(conn, "cfbd", now_iso(), summary)

    counts["skipped"] = skipped
    if message:
        return Result("cfbd", False, f"{summary}; stopped: {message}. Run it again later to pick up from here.",
                      counts)
    return Result("cfbd", True, summary, counts)


# ---------------------------------------------------------------- props

PLAYER_LOG_MAX_AGE = timedelta(hours=12)
ESPN_PROPS_MAX_AGE = timedelta(minutes=30)


def _fresh(conn: sqlite3.Connection, key: str, max_age: timedelta) -> bool:
    at = parse_time(get_meta(conn, key))
    return bool(at and datetime.now(timezone.utc) - at < max_age)


def _store_player_games(conn: sqlite3.Connection, league: str, season: int, rows: list[dict],
                        team: str | None = None) -> None:
    from cfbedge.analysis.props import player_key

    if team:
        # A team's box scores hold its players and the opponents it faced.
        conn.execute("DELETE FROM player_games WHERE league=? AND season=? AND (team=? OR opponent=?)",
                     (league, season, team, team))
    else:
        conn.execute("DELETE FROM player_games WHERE league=? AND season=?", (league, season))
    conn.executemany(
        "INSERT OR REPLACE INTO player_games (league, season, game_id, seq, player, player_key, position, team, "
        "opponent, pass_yds, rush_yds, rec, rec_yds, pass_td, td) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(league, season, r["game_id"], r["seq"], r["player"], player_key(r["player"]), r.get("position"),
          r["team"], r.get("opponent"), r["pass_yds"], r["rush_yds"], r["rec"], r["rec_yds"], r["pass_td"],
          r["td"]) for r in rows],
    )


def sync_player_logs(
    config: Config, db_path: Path | None, game_id: str, http: httpx.Client | None = None, force: bool = False
) -> Result:
    """This season's game-by-game player stats for both teams in a game.
    NFL: one free nflverse file for the whole league. College: one CFBD call
    per team. Each is refreshed at most every 12 hours."""
    with db.connect(db_path) as conn:
        game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
        if game is None:
            return Result("players", False, "Game not found")
        league, season = game["league"], game["season"]
        weeks = {r["id"]: (r["week"] or 0) + (100 if r["season_type"] == "postseason" else 0)
                 for r in conn.execute("SELECT id, week, season_type FROM games WHERE league=? AND season=?",
                                       (league, season))}
        matcher = TeamMatcher.from_db(conn, league)
        if league == "nfl":
            todo = [] if not force and _fresh(conn, f"player_games:nfl:{season}", PLAYER_LOG_MAX_AGE) else [None]
        else:
            todo = [t for t in (game["away"], game["home"])
                    if force or not _fresh(conn, f"player_games:v2:ncaaf:{season}:{t}", PLAYER_LOG_MAX_AGE)]
    if not todo:
        return Result("players", True, "Player stats are up to date", {"fetched": 0})
    if league == "ncaaf" and not config.cfbd_api_key:
        return Result("players", False, "College player stats need a CFBD key (press 5)")
    own = http is None
    http = http or client()
    fetched: dict[str | None, list[dict]] = {}
    try:
        if league == "nfl":
            text = nflverse.fetch_player_weeks(http, season)
            rows = [vars(p) for p in nflverse.parse_player_weeks(text or "") if p.season == season]
            fetched[None] = rows
        else:
            api = _cfbd(config, http, db_path)
            kinds = ["regular"] + (["postseason"] if game["season_type"] == "postseason" else [])
            for team in todo:
                rows = []
                for kind in kinds:
                    data = api.game_players(season, team, kind)
                    for r in cfbd_source.parse_game_players(data):
                        r["team"] = matcher.resolve(r["team"]) or r["team"]
                        r["opponent"] = matcher.resolve(r["opponent"] or "") or r["opponent"]
                        if team not in (r["team"], r["opponent"]):
                            continue
                        r["seq"] = weeks.get(r["game_id"]) or (
                            r["game_index"] + 1 + (100 if kind == "postseason" else 0))
                        rows.append(r)
                fetched[team] = rows
    except SourceError as e:
        return Result("players", False, str(e))
    finally:
        if own:
            http.close()
    at = now_iso()
    with db.connect(db_path) as conn:
        for team, rows in fetched.items():
            _store_player_games(conn, league, season, rows, team)
            # v2 college logs include the opponents' players: what each defense allowed.
            key = f"player_games:nfl:{season}" if team is None else f"player_games:v2:ncaaf:{season}:{team}"
            set_meta(conn, key, at)
    count = sum(len(r) for r in fetched.values())
    return Result("players", True, f"{count} player games", {"fetched": count})


def _event_id(config: Config, http: httpx.Client, db_path: Path | None, game: sqlite3.Row) -> str | None:
    """The game's Odds API event id, matched through the free /events list
    when no odds pull has matched it yet."""
    if game["odds_id"]:
        return game["odds_id"]
    league = game["league"]
    events, _ = odds_api.fetch_events(http, config.odds_api_key, leagues.get(league).odds_sport)
    with db.connect(db_path) as conn:
        matcher = TeamMatcher.from_db(conn, league)
        for event in events:
            gid, _ = match_event(conn, matcher, event, league)
            if gid == game["id"]:
                conn.execute("UPDATE games SET odds_id=? WHERE id=?", (event.id, gid))
                return event.id
    return None


def sync_props(config: Config, db_path: Path | None, game_id: str, http: httpx.Client | None = None) -> Result:
    """Every book's player props for one game. Costs up to config.props_cost
    credits (only prop types that come back are charged)."""
    with db.connect(db_path) as conn:
        game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    if game is None:
        return Result("props", False, "Game not found")
    league = game["league"]
    own = http is None
    http = http or client()
    try:
        event_id = _event_id(config, http, db_path, game)
        if not event_id:
            return Result("props", False, "The Odds API doesn't list this game, so it has no props there")
        outcomes, usage = odds_api.fetch_event_props(
            http, config.odds_api_key, leagues.get(league).odds_sport, event_id, config.prop_markets, config.regions)
    except SourceError as e:
        return Result("props", False, str(e))
    finally:
        if own:
            http.close()
    at = now_iso()
    with db.connect(db_path) as conn:
        conn.execute("DELETE FROM prop_quotes WHERE game_id=? AND source='oddsapi'", (game_id,))
        conn.executemany(
            "INSERT INTO prop_quotes (game_id, source, book, market, player, side, point, price, updated, fetched_at) "
            "VALUES (?, 'oddsapi', ?,?,?,?,?,?,?,?)",
            [(game_id, o.book, o.market, o.player, o.side, o.point, o.price, o.updated, at) for o in outcomes],
        )
        cost = usage.last_cost if usage.last_cost is not None else len({o.market for o in outcomes})
        db.log_usage(conn, "oddsapi", at, f"props:{league}", cost, usage.remaining, usage.used)
        if usage.remaining is not None:
            set_meta(conn, "oddsapi_remaining", usage.remaining)
            set_meta(conn, "oddsapi_used", usage.used)
            set_meta(conn, "oddsapi_checked_at", at)
    books = len({o.book for o in outcomes})
    players = len({o.player for o in outcomes})
    left = usage.remaining if usage.remaining is not None else "?"
    if not outcomes:
        return Result("props", True, f"No books have props for this game yet (cost {cost}, {left} credits left)",
                      {"outcomes": 0, "cost": cost, "remaining": usage.remaining})
    return Result("props", True, f"{players} players from {books} books, cost {cost} credits, {left} left",
                  {"outcomes": len(outcomes), "books": books, "players": players, "cost": cost,
                   "remaining": usage.remaining})


def sync_espn_props(db_path: Path | None, game_id: str, http: httpx.Client | None = None,
                    force: bool = False) -> Result:
    """DraftKings' NFL prop lines (no prices) and where they opened, free from
    ESPN. Refreshed at most every 30 minutes."""
    from cfbedge.sources import espn_props

    with db.connect(db_path) as conn:
        game = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
        if game is None or game["league"] != "nfl" or not game_id.isdigit():
            return Result("espn props", True, "", {"lines": 0})
        if not force and _fresh(conn, f"espn_props:{game_id}", ESPN_PROPS_MAX_AGE):
            return Result("espn props", True, "", {"lines": 0})
        ids = {r["school"]: r["espn_id"] for r in conn.execute(
            "SELECT school, espn_id FROM teams WHERE school IN (?, ?)", (game["home"], game["away"]))}
    own = http is None
    http = http or client()
    try:
        lines = espn_props.fetch_prop_bets(http, game_id)
        roster: dict[str, tuple[str, str, str]] = {}
        if lines:
            for team, espn_id in ids.items():
                if espn_id:
                    for aid, (name, pos) in espn_props.fetch_roster(http, espn_id).items():
                        roster[aid] = (name, pos, team)
    except SourceError as e:
        return Result("espn props", False, str(e))
    finally:
        if own:
            http.close()
    at = now_iso()
    rows = []
    for ln in lines:
        name, _, team = roster.get(ln.athlete_id, ("", "", None))
        if name:
            rows.append((game_id, ln.market, name, team, ln.point, ln.open_point, ln.updated, at))
    with db.connect(db_path) as conn:
        conn.execute("DELETE FROM prop_quotes WHERE game_id=? AND source='espn'", (game_id,))
        conn.executemany(
            "INSERT INTO prop_quotes (game_id, source, book, market, player, team, side, point, open_point, "
            "updated, fetched_at) VALUES (?, 'espn', 'draftkings', ?,?,?, 'line', ?,?,?,?)", rows)
        set_meta(conn, f"espn_props:{game_id}", at)
    return Result("espn props", True, f"{len(rows)} DraftKings lines from ESPN", {"lines": len(rows)})
