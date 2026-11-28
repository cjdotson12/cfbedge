from datetime import datetime, timezone

import httpx
import pytest

from cfbedge.config import Config
from cfbedge.sources import espn, odds_api, weather
from cfbedge.sources.cfbd import flatten
from cfbedge.sources.http import SourceError, get_json
from cfbedge.teams import TeamMatcher, normalize

from conftest import load, odds_event


def test_espn_scoreboard_parses():
    games = espn.parse_scoreboard(load("espn_scoreboard.json"))
    assert len(games) > 20
    g = games[0]
    assert g.id.isdigit() and g.home.school and g.away.school
    with_odds = [x for x in games if x.prices]
    assert with_odds, "ESPN's current shape should still carry odds"
    markets = {p.market for p in with_odds[0].prices}
    assert markets == {"h2h", "spreads", "totals"}
    home = next(p for p in with_odds[0].prices if p.market == "spreads" and p.side == "home")
    away = next(p for p in with_odds[0].prices if p.market == "spreads" and p.side == "away")
    assert home.point == -away.point


def test_espn_calendar():
    weeks = espn.parse_calendar(load("espn_scoreboard.json"))
    kinds = {w.season_type for w in weeks}
    assert kinds == {"regular", "postseason"}
    assert all(w.start < w.end for w in weeks)


def test_odds_api_parses_sides():
    data = [odds_event("e", "Texas Tech Red Raiders", "TCU Horned Frogs", "2026-11-27T01:00:00Z",
                       {"dk": (-600, +450, -14, -110, -110, 46.5, -110, -110)})]
    (event,) = odds_api.parse_events(data)
    sides = {(o.market, o.side, o.point, o.price) for o in event.outcomes}
    assert ("h2h", "home", None, -600) in sides
    assert ("spreads", "away", 14, -110) in sides
    assert ("totals", "over", 46.5, -110) in sides


def test_usage_headers():
    r = httpx.Response(200, headers={"x-requests-remaining": "497", "x-requests-used": "3", "x-requests-last": "3"})
    u = odds_api.usage_from(r)
    assert (u.remaining, u.used, u.last_cost) == (497, 3, 3)


def test_errors_never_leak_urls():
    def handler(request):
        return httpx.Response(401)

    c = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(SourceError) as e:
        get_json(c, "The Odds API", "https://api.the-odds-api.com/v4/x", params={"apiKey": "SECRET"})
    assert "SECRET" not in str(e.value) and "401" in str(e.value)


def test_team_matching():
    m = TeamMatcher({normalize("Texas Tech Red Raiders"): "Texas Tech"},
                    ["Texas Tech", "Miami", "Miami (OH)", "San José State", "Hawai'i"])
    assert m.resolve("Texas Tech Red Raiders") == "Texas Tech"
    assert m.resolve("Miami (OH) RedHawks") == "Miami (OH)"
    assert m.resolve("Miami Hurricanes") == "Miami"
    assert m.resolve("San Jose State Spartans") == "San José State"
    assert m.resolve("Hawaii Rainbow Warriors") == "Hawai'i"
    assert m.resolve("Nowhere Tech Llamas") is None


def test_flatten_nested_stats():
    out = {}
    flatten("", {"ppa": 0.2, "passingPlays": {"ppa": 0.3, "rate": 0.5}, "flag": True, "name": "x"}, out)
    assert out == {"ppa": 0.2, "passingPlays.ppa": 0.3, "passingPlays.rate": 0.5}


def test_weather_picks_kickoff_hour():
    data = {"hourly": {"time": ["2026-11-28T16:00", "2026-11-28T17:00", "2026-11-28T18:00"],
                       "temperature_2m": [40, 42, 44], "wind_speed_10m": [5, 10, 15]}}
    c = weather.pick_hour(data, datetime(2026, 11, 28, 16, 30, tzinfo=timezone.utc))
    assert c.temp_f == 42 and c.wind_mph == 10


def test_config_round_trip(tmp_path):
    path = tmp_path / "c.toml"
    c = Config.load(path)
    c.odds_api_key = 'abc"123'
    c.bankroll = 250.0
    c.save()
    loaded = Config.load(path)
    assert loaded.odds_api_key == 'abc"123' and loaded.bankroll == 250.0
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert c.refresh_cost == 3
