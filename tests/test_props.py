"""Player props: parsing, the main line, arbs and fair prices, and each
player's games set against the line."""

import csv
import io

import pytest
from textual.widgets import DataTable

from cfbedge import db, queries, sync
from cfbedge.analysis import props
from cfbedge.sources import cfbd, espn_props, nflverse, odds_api
from cfbedge.tui.app import CFBEdge

from conftest import load

GAME = "401873083"  # Denver Broncos @ Pittsburgh Steelers in the NFL fixture


def props_event():
    def ou(book, player, market, point, over, under):
        return {"key": book, "markets": [{"key": market, "last_update": "2026-11-27T12:00:00Z", "outcomes": [
            {"name": "Over", "description": player, "point": point, "price": over},
            {"name": "Under", "description": player, "point": point, "price": under}]}]}

    books = [
        ou("booka", "Bo Nix", "player_pass_yds", 230.5, +110, -140),  # generous over
        ou("bookb", "Bo Nix", "player_pass_yds", 230.5, -140, +105),  # generous under: with A, an arb
        ou("bookc", "Bo Nix", "player_pass_yds", 230.5, -115, -105),
        ou("bookd", "Bo Nix", "player_pass_yds", 240.5, -110, -110),  # a different number
        {"key": "booka", "markets": [{"key": "player_anytime_td", "outcomes": [
            {"name": "Yes", "description": "Courtland Sutton", "price": 150}]}]},
    ]
    return {"id": "nflprops", "bookmakers": books}


def player_csv(rows):
    cols = ["player_display_name", "position", "season", "week", "season_type", "game_id", "team", "opponent_team",
            "passing_yards", "passing_tds", "rushing_yards", "rushing_tds", "receptions", "receiving_yards",
            "receiving_tds"]
    out = io.StringIO()
    w = csv.DictWriter(out, cols)
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, 0) for c in cols})
    return out.getvalue()


NIX = [{"player_display_name": "Bo Nix", "position": "QB", "season": 2026, "week": w, "season_type": "REG",
        "game_id": f"2026_{w:02d}_DEN", "team": "DEN", "opponent_team": "KC", "passing_yards": y}
       for w, y in ((1, 250), (2, 200), (3, 231), (4, 180))]
SUTTON = [{"player_display_name": "Courtland Sutton", "position": "WR", "season": 2026, "week": w,
           "season_type": "REG", "game_id": f"2026_{w:02d}_DEN", "team": "DEN", "opponent_team": "LV",
           "receiving_tds": td} for w, td in ((1, 1), (2, 0), (3, 2))]


def test_player_key():
    assert props.player_key("D.J. Moore") == props.player_key("DJ Moore") == props.player_key("Dj Moore Jr.")
    assert props.player_key("Ja'Marr Chase") == "jamarr chase"
    assert props.player_key("Amon-Ra St. Brown") == "amonra st brown"


def test_parse_odds_api_props():
    outs = odds_api.parse_props(props_event())
    td = [o for o in outs if o.market == "player_anytime_td"]
    assert td[0].side == "over" and td[0].point == 0.5 and td[0].player == "Courtland Sutton"
    assert len([o for o in outs if o.market == "player_pass_yds"]) == 8


def test_summarize_main_line_arb_and_fair_price():
    quotes = [props.PropQuote(o.book, o.market, o.player, o.side, o.point, o.price)
              for o in odds_api.parse_props(props_event())]
    lines = {(l.player, l.market): l for l in props.summarize(quotes)}
    nix = lines[("Bo Nix", "player_pass_yds")]
    assert nix.point == 230.5 and nix.books == 3 and nix.other_lines == 1
    assert (nix.over.book, nix.under.book) == ("booka", "bookb")
    # 1/2.10 + 1/2.05 < 1
    assert nix.arb_pct is not None and 0.03 < nix.arb_pct < 0.04
    assert nix.fair_over is not None and 0.4 < nix.fair_over < 0.6


def test_record_against_the_line():
    log = [{"seq": 1, "opponent": "A", "pass_yds": 250}, {"seq": 3, "opponent": "C", "pass_yds": 231},
           {"seq": 2, "opponent": "B", "pass_yds": 200}]
    rec = props.record(log, "pass_yds", 230.5)
    assert [g.value for g in rec.games] == [231, 200, 250]  # latest first
    assert rec.hits == 2 and round(rec.average) == 227


def test_match_player_by_initial_and_last_name():
    logs = {"gabriel davis": [], "bo nix": []}
    assert props.match_player("Gabe Davis", logs) == "gabriel davis"
    assert props.match_player("Bo Nix", logs) == "bo nix"
    assert props.match_player("Someone Else", logs) is None


def test_nflverse_player_weeks():
    games = nflverse.parse_player_weeks(player_csv(NIX + SUTTON))
    nix = [g for g in games if g.player == "Bo Nix"]
    assert nix[0].team == "Denver Broncos" and nix[0].opponent == "Kansas City Chiefs"
    assert [g.td for g in games if g.player == "Courtland Sutton"] == [1, 0, 2]


def test_cfbd_game_players_keeps_both_teams():
    data = [{"id": 1, "teams": [
        {"team": "Ohio State", "categories": [
            {"name": "passing", "types": [{"name": "YDS", "athletes": [{"id": "9", "name": "Julian Sayin", "stat": "235"}]}]},
            {"name": "rushing", "types": [{"name": "TD", "athletes": [{"id": "9", "name": "Julian Sayin", "stat": "1"}]}]}]},
        {"team": "Michigan", "categories": [
            {"name": "passing", "types": [{"name": "YDS", "athletes": [{"id": "5", "name": "Bryce Underwood", "stat": "150"}]}]}]},
    ]}]
    rows = {r["player"]: r for r in cfbd.parse_game_players(data)}
    sayin, underwood = rows["Julian Sayin"], rows["Bryce Underwood"]
    assert sayin["pass_yds"] == 235 and sayin["td"] == 1 and sayin["opponent"] == "Michigan"
    # The opponent's players are kept too: what Ohio State's defense allowed.
    assert underwood["team"] == "Michigan" and underwood["opponent"] == "Ohio State"


def test_espn_prop_bets():
    items = [
        {"athlete": {"$ref": "http://x/athletes/123?lang=en"}, "type": {"name": "Total Passing Yards (incl. overtime)"},
         "current": {"target": {"value": 236.5}}, "open": {"target": {"value": 233.5}}, "lastUpdated": "t"},
        {"athlete": {"$ref": "http://x/athletes/123"}, "type": {"name": "Anytime Touchdown Scorer"},
         "current": {}, "open": {}},
    ]
    (line,) = espn_props.parse_prop_bets(items)
    assert (line.athlete_id, line.market, line.point, line.open_point) == ("123", "player_pass_yds", 236.5, 233.5)
    roster = espn_props.parse_roster({"athletes": [{"items": [{"id": 123, "fullName": "Bo Nix",
                                                                "position": {"abbreviation": "QB"}}]}]})
    assert roster == {"123": ("Bo Nix", "QB")}


def _seed_props(path, config, monkeypatch):
    """Store this game's props and Denver's player games, with no network."""
    with db.connect(path) as conn:
        conn.execute("UPDATE games SET odds_id='nflprops' WHERE id=?", (GAME,))
    monkeypatch.setattr(odds_api, "fetch_event_props",
                        lambda *a, **k: (odds_api.parse_props(props_event()), odds_api.Usage(470, 30, 2)))
    monkeypatch.setattr(nflverse, "fetch_player_weeks", lambda c, season: player_csv(NIX + SUTTON))
    config.odds_api_key = "test"
    r = sync.sync_props(config, path, GAME)
    assert r.ok and r.details["cost"] == 2, r.message
    r = sync.sync_player_logs(config, path, GAME)
    assert r.ok and r.details["fetched"] == 7, r.message


def test_props_store_and_history(nfl_db, config, monkeypatch):
    _seed_props(nfl_db, config, monkeypatch)
    with db.connect(nfl_db) as conn:
        g = queries.game(conn, GAME)
        quotes = queries.prop_quotes(conn, GAME)
        logs = queries.player_logs(conn, g, [q.player for q in quotes])
        assert sync.get_meta(conn, "oddsapi_remaining") == 470
        usage = conn.execute("SELECT endpoint, cost FROM api_usage ORDER BY rowid DESC LIMIT 1").fetchone()
        assert tuple(usage) == ("props:nfl", 2)
    nix = next(l for l in props.summarize(quotes) if l.player == "Bo Nix")
    rec = props.record(logs[props.match_player("Bo Nix", logs)], nix.stat, nix.point)
    assert rec.hits == 2 and len(rec.games) == 4
    # Stats are fresh for 12 hours: a second look downloads nothing.
    assert sync.sync_player_logs(config, nfl_db, GAME).details["fetched"] == 0


async def test_props_screen(nfl_db, config, monkeypatch, tmp_path):
    _seed_props(nfl_db, config, monkeypatch)
    free = sync.Result("x", True, "", {"lines": 0, "fetched": 0})
    monkeypatch.setattr(sync, "sync_espn_props", lambda *a, **k: free)
    monkeypatch.setattr(sync, "sync_player_logs", lambda *a, **k: free)
    theme = tmp_path / "colors.toml"
    theme.write_text('accent = "#94a3ce"\n')
    app = CFBEdge(config=config, db_path=nfl_db, theme_path=theme, background=False)
    async with app.run_test(size=(180, 50)) as pilot:
        app.open_game(GAME)
        await pilot.pause()
        await pilot.press("p")
        await pilot.pause()
        screen = app.screen
        table = screen.query_one("#props", DataTable)
        assert table.row_count == 2
        cells = [str(c) for c in table.get_row_at(0)]
        assert cells[0] == "Bo Nix" and cells[8] == "2/4" and "ARB" in cells[7]
        assert "250" in cells[10]
        detail = str(screen.query_one("#prop-detail").render())
        assert "Bo Nix" in detail and "Steelers defense vs pass yds" in detail
        await pilot.press("f")  # pass yards only
        await pilot.pause()
        assert table.row_count == 1



@pytest.fixture
def nfl_db(tmp_path):
    path = db.init(tmp_path / "nfl.db")
    sync.store_scoreboard(path, load("espn_nfl_scoreboard.json"), "nfl")
    return path


def test_defense_log_and_rank(tmp_path):
    from cfbedge.sources.nflverse import TEAMS

    path = db.init(tmp_path / "d.db")
    abbrs = sorted({a for a in TEAMS if a not in ("OAK", "SD", "STL", "LAR")})
    rows = []
    # Every team plays three games against KC's offense; Denver gives up the most.
    for i, abbr in enumerate(abbrs):
        for week in (1, 2, 3):
            rows.append({"player_display_name": "Patrick Mahomes", "position": "QB", "season": 2026, "week": week,
                         "season_type": "REG", "game_id": f"g{abbr}{week}", "team": "KC", "opponent_team": abbr,
                         "passing_yards": 200 + (100 if abbr == "DEN" else i)})
            rows.append({"player_display_name": "Travis Kelce", "position": "TE", "season": 2026, "week": week,
                         "season_type": "REG", "game_id": f"g{abbr}{week}", "team": "KC", "opponent_team": abbr,
                         "receiving_yards": 50, "receptions": 5})
    with db.connect(path) as conn:
        sync._store_player_games(conn, "nfl", 2026, [vars(p) for p in nflverse.parse_player_weeks(player_csv(rows))])
        log = queries.defense_log(conn, "nfl", 2026, "Denver Broncos", "pass_yds", "QB")
        assert [x["top"] for x in log] == [300, 300, 300] and log[0]["offense"] == "Kansas City Chiefs"
        te = queries.defense_log(conn, "nfl", 2026, "Denver Broncos", "rec_yds", "WR")
        assert te[0]["top"] is None and te[0]["total"] == 50  # no WR caught one; the team total still counts
        rank, n, avg = queries.defense_rank(conn, "nfl", 2026, "Denver Broncos", "pass_yds")
        assert (rank, n, avg) == (1, 32, 300)
        assert queries.defense_rank(conn, "nfl", 2026, "Denver Broncos", "pass_yds", min_teams=40) is None
