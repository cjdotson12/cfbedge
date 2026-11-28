"""The NFL alongside college football."""

import sqlite3

import pytest
from textual.widgets import DataTable

from cfbedge import db, queries, sync
from cfbedge.sources import espn, nflverse, odds_api
from cfbedge.tui.app import CFBEdge

from conftest import FIXTURES, load, odds_event


def test_espn_nfl_scoreboard_uses_full_team_names():
    games = espn.parse_scoreboard(load("espn_nfl_scoreboard.json"), "nfl")
    assert games
    names = {g.home.school for g in games} | {g.away.school for g in games}
    # Full names, never a bare city that two teams share.
    assert all(" " in n for n in names)
    assert all(g.home.conference is None for g in games)
    assert any(g.prices for g in games)


def test_nflverse_games():
    games = {g.id: g for g in nflverse.parse_games((FIXTURES / "nflverse_games.csv").read_text())}
    old = games["400791500"]
    # OAK and STL are today's Raiders and Rams.
    assert old.away == "Las Vegas Raiders" and old.home == "Cleveland Browns"
    # spread_line 3.5 means the home team was expected to win by 3.5.
    assert old.home_spread == -3.5 and old.total == 43.5
    assert games["400791550"].home == "Los Angeles Rams" and games["400791550"].indoor
    lv_den = games["401772944"]
    assert lv_den.start_time == "2025-11-07T01:15:00+00:00"  # 8:15 PM Eastern
    assert lv_den.home_ml == -500 and lv_den.temp_f == 60
    sb = games["401772988"]
    assert sb.season_type == "postseason" and sb.neutral
    future = games["401873184"]
    assert future.home_points is None and future.home_spread is None
    only_2015 = nflverse.parse_games((FIXTURES / "nflverse_games.csv").read_text(), {2015})
    assert {g.season for g in only_2015} == {2015}


def test_nflverse_team_stats():
    stats = nflverse.parse_team_stats((FIXTURES / "nflverse_team_stats.csv").read_text())
    assert set(stats) == {"Kansas City Chiefs", "Las Vegas Raiders", "Arizona Cardinals"}
    ari = stats["Arizona Cardinals"]
    assert ari["games"] == 17
    assert -1 < ari["off_epa"] < 1


@pytest.fixture
def both(seeded):
    """The seeded college slate plus this week's real NFL slate."""
    sync.store_scoreboard(seeded["path"], load("espn_nfl_scoreboard.json"), "nfl")
    return seeded


def test_leagues_are_kept_apart(both):
    with db.connect(both["path"]) as conn:
        counts = dict(conn.execute("SELECT league, COUNT(*) FROM games GROUP BY league").fetchall())
        assert counts["ncaaf"] > 20 and counts["nfl"] > 5
        assert queries.weeks(conn, "nfl") and queries.weeks(conn, "ncaaf")
        nfl_aliases = conn.execute("SELECT COUNT(*) FROM team_aliases WHERE league='nfl'").fetchone()[0]
        assert nfl_aliases > 10


def test_nfl_odds_match_nfl_games(both):
    data = load("espn_nfl_scoreboard.json")
    event = data["events"][0]
    comp = event["competitions"][0]
    names = {c["homeAway"]: c["team"]["displayName"] for c in comp["competitors"]}
    start = event["date"].replace("Z", ":00Z")
    odds = [odds_event("nfl1", names["home"], names["away"], start,
                       {"booka": (-200, +170, -4.5, -110, -110, 44.5, -110, -110)})]
    result = sync.store_odds(both["path"], odds_api.parse_events(odds), odds_api.Usage(440, 60, 3), 3, "nfl")
    assert result.details["matched"] == 1
    with db.connect(both["path"]) as conn:
        row = conn.execute("SELECT league FROM games WHERE odds_id='nfl1'").fetchone()
        assert row["league"] == "nfl"
        usage = conn.execute("SELECT endpoint FROM api_usage ORDER BY rowid DESC LIMIT 1").fetchone()
        assert usage["endpoint"] == "odds:nfl"


def test_nfl_history_store(tmp_path, monkeypatch):
    path = db.init(tmp_path / "n.db")
    text = (FIXTURES / "nflverse_games.csv").read_text()
    stats = (FIXTURES / "nflverse_team_stats.csv").read_text()
    monkeypatch.setattr(nflverse, "fetch_games", lambda c: text)
    monkeypatch.setattr(nflverse, "fetch_team_stats", lambda c, y: stats if y == 2025 else None)
    result = sync.sync_nfl_history(path, [2015, 2025])
    assert result.ok, result.message
    with db.connect(path) as conn:
        (raiders_2015,) = [s for s in queries.team_history(conn, "Las Vegas Raiders") if s.season == 2015]
        # Raiders won 27-20 as 3.5-point underdogs: a cover, and 47 points went over 43.5.
        assert (raiders_2015.wins, raiders_2015.ats_w, raiders_2015.over) == (1, 1, 1)
        wx = conn.execute("SELECT temp_f FROM weather WHERE game_id='401772944'").fetchone()
        assert wx["temp_f"] == 60
        profile = queries.team_profile(conn, "Arizona Cardinals", 2025)
        assert "off_epa" in profile and "turnovers" in profile


def test_migrates_a_version_1_database(tmp_path):
    path = tmp_path / "v1.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE teams (school TEXT PRIMARY KEY, cfbd_id INTEGER, espn_id TEXT, mascot TEXT,
            abbreviation TEXT, conference TEXT, classification TEXT, color TEXT);
        CREATE TABLE team_aliases (alias TEXT PRIMARY KEY, school TEXT NOT NULL);
        CREATE TABLE games (id TEXT PRIMARY KEY, odds_id TEXT UNIQUE, season INTEGER, week INTEGER,
            season_type TEXT, start_time TEXT, home TEXT, away TEXT, home_conf TEXT, away_conf TEXT,
            neutral INTEGER DEFAULT 0, conference_game INTEGER DEFAULT 0, venue TEXT, city TEXT, state TEXT,
            indoor INTEGER, venue_id INTEGER, home_points INTEGER, away_points INTEGER, status TEXT,
            completed INTEGER DEFAULT 0);
        CREATE TABLE api_usage (source TEXT, at TEXT, endpoint TEXT, cost INTEGER, remaining INTEGER, used INTEGER);
        CREATE TABLE sync_log (source TEXT PRIMARY KEY, last_at TEXT, detail TEXT);
        INSERT INTO meta VALUES ('calendar', '[]'), ('calendar_season', '2026');
        INSERT INTO team_aliases VALUES ('alabama crimson tide', 'Alabama');
        INSERT INTO games (id, home, away) VALUES ('1', 'Alabama', 'Auburn');
        INSERT INTO api_usage VALUES ('oddsapi', 't', 'odds', 3, 400, 100);
        INSERT INTO sync_log VALUES ('espn', 't', 'x');
    """)
    conn.commit()
    conn.close()
    db.init(path)
    with db.connect(path) as conn:
        assert conn.execute("SELECT league FROM games WHERE id='1'").fetchone()[0] == "ncaaf"
        assert conn.execute("SELECT league, school FROM team_aliases").fetchone()[:] == ("ncaaf", "Alabama")
        assert sync.get_meta(conn, "calendar_season:ncaaf") == 2026
        assert conn.execute("SELECT endpoint FROM api_usage").fetchone()[0] == "odds:ncaaf"
        assert conn.execute("SELECT source FROM sync_log").fetchone()[0] == "espn:ncaaf"
    db.init(path)  # running again changes nothing


async def test_league_switch_in_app(both, config, tmp_path):
    theme = tmp_path / "colors.toml"
    theme.write_text('accent = "#94a3ce"\n')
    app = CFBEdge(config=config, db_path=both["path"], theme_path=theme, background=False)
    async with app.run_test(size=(160, 50)) as pilot:
        board = app.screen.query_one("#board", DataTable)
        college_rows = board.row_count
        await pilot.press("l")
        await pilot.pause()
        assert app.league == "nfl"
        assert 0 < board.row_count < college_rows
        await pilot.press("enter")
        await pilot.pause()
        assert "NFL" in str(app.screen.query_one("#title").render())


async def test_opportunities_league_filter(both, config, tmp_path):
    theme = tmp_path / "colors.toml"
    theme.write_text('accent = "#94a3ce"\n')
    app = CFBEdge(config=config, db_path=both["path"], theme_path=theme, background=False)
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.press("2")
        await pilot.pause()
        screen = app.screen
        table = screen.query_one("#opps", DataTable)

        def leagues_shown():
            return {str(table.get_row_at(i)[2]) for i in range(table.row_count)}

        assert screen.league is None and table.row_count
        assert "CFB" in str(screen.query_one("#title").render())
        await pilot.press("l")
        await pilot.pause()
        assert screen.league == app.league == "ncaaf"
        assert leagues_shown() <= {"CFB"}
        await pilot.press("l")
        await pilot.pause()
        assert screen.league == app.league == "nfl"
        assert leagues_shown() <= {"NFL"}
        await pilot.press("l")
        await pilot.pause()
        assert screen.league is None
