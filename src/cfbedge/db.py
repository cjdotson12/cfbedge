"""SQLite storage shared by the TUI and the headless commands.

Every function takes a path and opens its own short-lived connection, so the
TUI's background workers and the UI thread never share a connection. WAL mode
lets a refresh write while the board reads.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from cfbedge.config import data_dir

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- College teams are stored by school ("Alabama"), NFL teams by full name
-- ("Kansas City Chiefs"), so the two never collide.
CREATE TABLE IF NOT EXISTS teams (
    school TEXT PRIMARY KEY,
    league TEXT NOT NULL DEFAULT 'ncaaf',
    cfbd_id INTEGER,
    espn_id TEXT,
    mascot TEXT,
    abbreviation TEXT,
    conference TEXT,
    classification TEXT,
    color TEXT
);

-- Every spelling of a team seen in any source, normalized, mapped to the
-- name games are stored under. Per league: "Washington" is a college team
-- and an NFL city.
CREATE TABLE IF NOT EXISTS team_aliases (
    league TEXT NOT NULL DEFAULT 'ncaaf',
    alias TEXT NOT NULL,
    school TEXT NOT NULL,
    PRIMARY KEY (league, alias)
);

CREATE TABLE IF NOT EXISTS venues (
    id INTEGER PRIMARY KEY,
    name TEXT, city TEXT, state TEXT,
    lat REAL, lon REAL, elevation REAL,
    dome INTEGER, grass INTEGER, timezone TEXT
);

CREATE TABLE IF NOT EXISTS geo_cache (
    city TEXT, state TEXT, lat REAL, lon REAL,
    PRIMARY KEY (city, state)
);

-- ESPN event ids and CFBD game ids are the same number, so one id serves both
-- (nflverse records the ESPN id too).
-- Odds API events are matched onto these by teams and kickoff.
CREATE TABLE IF NOT EXISTS games (
    id TEXT PRIMARY KEY,
    league TEXT NOT NULL DEFAULT 'ncaaf',
    odds_id TEXT UNIQUE,
    season INTEGER, week INTEGER, season_type TEXT,
    start_time TEXT,
    home TEXT, away TEXT,
    home_conf TEXT, away_conf TEXT,
    neutral INTEGER DEFAULT 0, conference_game INTEGER DEFAULT 0,
    venue TEXT, city TEXT, state TEXT, indoor INTEGER,
    venue_id INTEGER,
    home_points INTEGER, away_points INTEGER,
    status TEXT, completed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS games_week ON games (season, season_type, week);
CREATE INDEX IF NOT EXISTS games_start ON games (start_time);

-- A row per price change: the newest row per book/market/side is the current
-- line, and the series is the line's movement. An unchanged price only moves
-- last_seen forward, so the table grows with changes, not with pulls.
CREATE TABLE IF NOT EXISTS odds_snapshots (
    game_id TEXT NOT NULL,
    book TEXT NOT NULL,
    market TEXT NOT NULL,       -- h2h, spreads, totals
    side TEXT NOT NULL,         -- home, away, over, under
    point REAL,
    price INTEGER NOT NULL,     -- American odds
    book_updated TEXT,
    fetched_at TEXT NOT NULL,   -- first pull that saw this price
    last_seen TEXT NOT NULL,    -- latest pull that still saw it
    source TEXT NOT NULL        -- oddsapi, espn
);
CREATE INDEX IF NOT EXISTS snapshots_game ON odds_snapshots (game_id, market, fetched_at);

-- Opening lines as a book reports them (ESPN publishes these), used as the
-- start of a line's movement when cfbedge wasn't running at open.
CREATE TABLE IF NOT EXISTS opening_lines (
    game_id TEXT, book TEXT, market TEXT, side TEXT, point REAL, price INTEGER,
    PRIMARY KEY (game_id, book, market, side)
);

CREATE TABLE IF NOT EXISTS historical_lines (
    game_id TEXT, provider TEXT,
    spread REAL, spread_open REAL,     -- home perspective, negative = home favored
    total REAL, total_open REAL,
    home_ml INTEGER, away_ml INTEGER,
    PRIMARY KEY (game_id, provider)
);

CREATE TABLE IF NOT EXISTS team_season_stats (
    season INTEGER, team TEXT, stat TEXT, value REAL,
    PRIMARY KEY (season, team, stat)
);

CREATE TABLE IF NOT EXISTS advanced_stats (
    season INTEGER, team TEXT, side TEXT, stat TEXT, value REAL,
    PRIMARY KEY (season, team, side, stat)
);

CREATE TABLE IF NOT EXISTS player_season_stats (
    season INTEGER, player_id TEXT, player TEXT, position TEXT, team TEXT,
    category TEXT, stat_type TEXT, value REAL,
    PRIMARY KEY (season, player_id, category, stat_type)
);

CREATE TABLE IF NOT EXISTS ratings (
    season INTEGER, team TEXT, system TEXT, rating REAL,
    PRIMARY KEY (season, team, system)
);

CREATE TABLE IF NOT EXISTS weather (
    game_id TEXT PRIMARY KEY,
    temp_f REAL, wind_mph REAL, gust_mph REAL,
    precip_in REAL, precip_prob REAL, code INTEGER,
    source TEXT, fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS api_usage (
    source TEXT, at TEXT, endpoint TEXT, cost INTEGER,
    remaining INTEGER, used INTEGER
);

-- Player props for one game, replaced on each pull per source. ESPN's
-- DraftKings lines carry no price but do carry the opening number.
CREATE TABLE IF NOT EXISTS prop_quotes (
    game_id TEXT NOT NULL, source TEXT NOT NULL, book TEXT NOT NULL, market TEXT NOT NULL,
    player TEXT NOT NULL, team TEXT, side TEXT NOT NULL, point REAL, open_point REAL, price INTEGER,
    updated TEXT, fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS prop_quotes_game ON prop_quotes (game_id, source);

-- Each player's stats in each game, to set props against.
CREATE TABLE IF NOT EXISTS player_games (
    league TEXT NOT NULL, season INTEGER NOT NULL, game_id TEXT NOT NULL, seq INTEGER,
    player TEXT NOT NULL, player_key TEXT NOT NULL, position TEXT, team TEXT NOT NULL, opponent TEXT,
    pass_yds REAL, rush_yds REAL, rec REAL, rec_yds REAL, pass_td REAL, td REAL,
    PRIMARY KEY (league, game_id, team, player_key)
);
CREATE INDEX IF NOT EXISTS player_games_team ON player_games (league, season, team);

CREATE TABLE IF NOT EXISTS sync_log (source TEXT PRIMARY KEY, last_at TEXT, detail TEXT);
"""


def default_path() -> Path:
    return data_dir() / "cfbedge.db"


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = path or default_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def migrate(conn: sqlite3.Connection) -> None:
    """Bring a database from an earlier version up to date in place."""
    # v2: NFL. Everything stored before is college football.
    for table in ("games", "teams"):
        if "league" not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN league TEXT NOT NULL DEFAULT 'ncaaf'")
    if "league" not in _columns(conn, "team_aliases"):
        conn.executescript("""
            ALTER TABLE team_aliases RENAME TO team_aliases_v1;
            CREATE TABLE team_aliases (
                league TEXT NOT NULL DEFAULT 'ncaaf', alias TEXT NOT NULL, school TEXT NOT NULL,
                PRIMARY KEY (league, alias));
            INSERT INTO team_aliases (league, alias, school) SELECT 'ncaaf', alias, school FROM team_aliases_v1;
            DROP TABLE team_aliases_v1;
        """)
    for old, new in (("calendar", "calendar:ncaaf"), ("calendar_season", "calendar_season:ncaaf")):
        conn.execute("UPDATE OR IGNORE meta SET key=? WHERE key=?", (new, old))
    conn.execute("UPDATE api_usage SET endpoint='odds:ncaaf' WHERE source='oddsapi' AND endpoint='odds'")
    for old, new in (("espn", "espn:ncaaf"), ("oddsapi", "oddsapi:ncaaf")):
        conn.execute("UPDATE OR IGNORE sync_log SET source=? WHERE source=?", (new, old))
    conn.execute("CREATE INDEX IF NOT EXISTS games_league_start ON games (league, start_time)")


def init(path: Path | None = None) -> Path:
    path = path or default_path()
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        migrate(conn)
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
    return path


def log_sync(conn: sqlite3.Connection, source: str, at: str, detail: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO sync_log (source, last_at, detail) VALUES (?, ?, ?)",
        (source, at, detail),
    )


def log_usage(
    conn: sqlite3.Connection,
    source: str,
    at: str,
    endpoint: str,
    cost: int,
    remaining: int | None = None,
    used: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO api_usage (source, at, endpoint, cost, remaining, used) VALUES (?, ?, ?, ?, ?, ?)",
        (source, at, endpoint, cost, remaining, used),
    )
