"""A season backfill keeps going when CFBD's slow advanced stats time out."""

from cfbedge import db, queries, sync
from cfbedge.sources import cfbd
from cfbedge.sources.http import SourceError


def fake_cfbd(monkeypatch, fail_advanced=True):
    calls = []

    def endpoint(name, data):
        def call(self, year, *a, **k):
            calls.append(name)
            if name == "advanced" and fail_advanced:
                raise SourceError("CollegeFootballData timed out (the service is slow or busy)")
            return data
        return call

    monkeypatch.setattr(cfbd.CFBD, "games", endpoint("games", [
        {"id": 1, "season": 2021, "week": 1, "seasonType": "regular", "startDate": "2021-09-04T19:30:00Z",
         "homeTeam": "Alabama", "awayTeam": "Miami", "homePoints": 44, "awayPoints": 13, "completed": True}]))
    monkeypatch.setattr(cfbd.CFBD, "lines", endpoint("lines", []))
    monkeypatch.setattr(cfbd.CFBD, "team_stats", endpoint("team_stats", []))
    monkeypatch.setattr(cfbd.CFBD, "ppa_teams", endpoint("ppa", [
        {"team": "Alabama", "offense": {"overall": 0.31}, "defense": {"overall": 0.05}}]))
    monkeypatch.setattr(cfbd.CFBD, "advanced_stats", endpoint("advanced", []))
    monkeypatch.setattr(cfbd.CFBD, "player_stats", endpoint("players", [
        {"playerId": 7, "player": "Bryce Young", "position": "QB", "team": "Alabama", "category": "passing",
         "statType": "YDS", "stat": "4872"}]))
    for name in ("sp", "elo", "fpi", "talent"):
        monkeypatch.setattr(cfbd.CFBD, name, endpoint(name, []))
    return calls


def test_advanced_timeout_is_skipped_not_fatal(tmp_path, config, monkeypatch):
    path = db.init(tmp_path / "c.db")
    config.cfbd_api_key = "test"
    calls = fake_cfbd(monkeypatch)
    result = sync.sync_season(config, 2021, path)
    assert result.ok, result.message
    assert "timed out" in result.message and "players 1" in result.message
    assert result.details["skipped"] == ["advanced"]
    with db.connect(path) as conn:
        profile = queries.team_profile(conn, "Alabama", 2021)
        assert profile["off_epa"] == 0.31 and profile["def_epa"] == 0.05
        done = sync.get_meta(conn, "cfbd_done_2021")
    # Everything but the skipped part is final; the next run retries only that.
    assert "advanced" not in done and "players" in done
    calls.clear()
    fake_cfbd(monkeypatch, fail_advanced=False)
    assert sync.sync_season(config, 2021, path).ok


def test_required_part_failure_stops_and_resumes(tmp_path, config, monkeypatch):
    path = db.init(tmp_path / "c.db")
    config.cfbd_api_key = "test"
    fake_cfbd(monkeypatch, fail_advanced=False)

    def boom(self, year):
        raise SourceError("CollegeFootballData timed out (the service is slow or busy)")

    monkeypatch.setattr(cfbd.CFBD, "player_stats", boom)
    result = sync.sync_season(config, 2021, path)
    assert not result.ok and "pick up from here" in result.message
    with db.connect(path) as conn:
        done = set(sync.get_meta(conn, "cfbd_done_2021"))
    assert {"games", "ppa", "advanced"} <= done and "players" not in done
