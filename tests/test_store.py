from cfbedge import db, queries, sync
from cfbedge.sources import odds_api

from conftest import odds_event


def test_odds_match_onto_espn_game(seeded, config):
    with db.connect(seeded["path"]) as conn:
        row = conn.execute("SELECT odds_id FROM games WHERE id=?", (seeded["game_id"],)).fetchone()
        assert row["odds_id"] == "evt1"
        quotes = queries.current_quotes(conn, seeded["game_id"])
        books = {q.book for q in quotes}
        # Four Odds API books plus ESPN's DraftKings line.
        assert {"booka", "bookb", "bookc", "bookd"} <= books


def test_signals_found_on_seeded_game(seeded, config):
    with db.connect(seeded["path"]) as conn:
        g = queries.game(conn, seeded["game_id"])
        s = queries.summarize(conn, g, config)
    assert s.arbs, "booka home +150 with bookb away +210 is an arb"
    assert any(m.market == "totals" for m in s.middles), "over 50.5 / under 52.5 is a middle"


def later(monkeypatch, minutes=45):
    from datetime import datetime, timedelta, timezone
    stamp = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).replace(microsecond=0).isoformat()
    monkeypatch.setattr(sync, "now_iso", lambda: stamp)


def test_unchanged_prices_only_move_last_seen(seeded, monkeypatch):
    later(monkeypatch)
    path = seeded["path"]
    with db.connect(path) as conn:
        before = conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
        game = conn.execute("SELECT start_time FROM games WHERE id=?", (seeded["game_id"],)).fetchone()
    data = [odds_event("evt1", seeded["home"], seeded["away"], game["start_time"].replace("+00:00", "Z"),
                       {"booka": (+150, -200, -3.5, -110, -110, 50.5, -110, -110)})]
    sync.store_odds(path, odds_api.parse_events(data), odds_api.Usage(447, 53, 3), 3)
    with db.connect(path) as conn:
        after = conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0]
        quotes = queries.current_quotes(conn, seeded["game_id"])
    assert after == before
    # Books missing from the newest pull have pulled their lines.
    assert "bookb" not in {q.book for q in quotes if q.book != "draftkings"}


def test_line_move_creates_a_row(seeded, monkeypatch):
    later(monkeypatch)
    path = seeded["path"]
    with db.connect(path) as conn:
        game = conn.execute("SELECT start_time FROM games WHERE id=?", (seeded["game_id"],)).fetchone()
    data = [odds_event("evt1", seeded["home"], seeded["away"], game["start_time"].replace("+00:00", "Z"),
                       {"booka": (+150, -200, -5.5, -110, -110, 50.5, -110, -110)})]
    result = sync.store_odds(path, odds_api.parse_events(data), odds_api.Usage(447, 53, 3), 3)
    assert result.details["matched"] == 1
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT point FROM odds_snapshots WHERE game_id=? AND book='booka' AND market='spreads' AND side='home' "
            "ORDER BY rowid", (seeded["game_id"],)).fetchall()
    assert [r["point"] for r in rows] == [-3.5, -5.5]


def test_unmatched_event_kept_under_its_own_id(seeded):
    data = [odds_event("evtX", "Nowhere Tech Llamas", "Somewhere A&M Yaks", "2026-11-28T17:00:00Z",
                       {"booka": (-120, +100, -1.5, -110, -110, 44.5, -110, -110)})]
    result = sync.store_odds(seeded["path"], odds_api.parse_events(data), odds_api.Usage(444, 56, 3), 3)
    assert result.details["created"] == 1
    with db.connect(seeded["path"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM games WHERE id='odds:evtX'").fetchone()[0] == 1


def test_team_history_ats(tmp_path):
    path = db.init(tmp_path / "h.db")
    with db.connect(path) as conn:
        conn.execute("INSERT INTO games (id, season, home, away, home_points, away_points, completed, start_time) "
                     "VALUES ('1', 2024, 'A', 'B', 30, 20, 1, '2024-09-01T00:00:00+00:00')")
        conn.execute("INSERT INTO historical_lines (game_id, provider, spread, total) VALUES ('1','consensus',-7,45)")
        conn.execute("INSERT INTO games (id, season, home, away, home_points, away_points, completed, start_time) "
                     "VALUES ('2', 2024, 'B', 'A', 24, 21, 1, '2024-10-01T00:00:00+00:00')")
        conn.execute("INSERT INTO historical_lines (game_id, provider, spread, total) VALUES ('2','consensus',-3,50)")
        (season,) = queries.team_history(conn, "A")
    # Game 1: A won by 10 laying 7 -> cover; over 45. Game 2: A lost by 3 getting 3 -> push; under 50.
    assert (season.wins, season.losses) == (1, 1)
    assert (season.ats_w, season.ats_l, season.ats_p) == (1, 0, 1)
    assert (season.over, season.under) == (1, 1)


def test_storage_summary(seeded):
    from cfbedge import db, queries

    with db.connect(seeded["path"]) as conn:
        kinds = {k.label: k for k in queries.storage_summary(conn)}
    games = kinds["Games and scores"]
    assert games.rows == games.cfb > 20 and games.nfl == 0
    assert kinds["Odds price changes"].rows > 0 and kinds["Odds price changes"].seasons
    assert kinds["Player props"].rows == 0
    # dbstat ships with the SQLite in Python builds we support; sizes are bytes.
    assert games.size is None or games.size > 0
