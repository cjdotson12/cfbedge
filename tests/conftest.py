import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cfbedge import db, sync
from cfbedge.config import Config
from cfbedge.sources import odds_api

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Never touch the real config, database or Omarchy theme."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CFBEDGE_ODDS_API_KEY", raising=False)
    monkeypatch.delenv("CFBEDGE_CFBD_API_KEY", raising=False)


def odds_event(event_id, home, away, start, books):
    """An Odds API /odds event. books: {key: (home_ml, away_ml, home_spread, home_spread_price,
    away_spread_price, total, over_price, under_price)}"""
    bookmakers = []
    for key, (hml, aml, hs, hsp, asp, tot, op, up) in books.items():
        bookmakers.append({
            "key": key, "title": key.title(), "last_update": start,
            "markets": [
                {"key": "h2h", "outcomes": [{"name": home, "price": hml}, {"name": away, "price": aml}]},
                {"key": "spreads", "outcomes": [{"name": home, "price": hsp, "point": hs},
                                                {"name": away, "price": asp, "point": -hs}]},
                {"key": "totals", "outcomes": [{"name": "Over", "price": op, "point": tot},
                                               {"name": "Under", "price": up, "point": tot}]},
            ],
        })
    return {"id": event_id, "sport_key": "americanfootball_ncaaf", "commence_time": start,
            "home_team": home, "away_team": away, "bookmakers": bookmakers}


@pytest.fixture
def seeded(tmp_path):
    """A database with this week's real ESPN slate and synthetic multi-book odds
    on the first upcoming game, built to contain an arb, +EV and a middle."""
    path = db.init(tmp_path / "test.db")
    board = load("espn_scoreboard.json")
    # Shift every game into the future so it counts as upcoming.
    now = datetime.now(timezone.utc)
    events = board["events"]
    for i, e in enumerate(events):
        e["date"] = (now + timedelta(hours=6 + i)).strftime("%Y-%m-%dT%H:%MZ")
        for c in e.get("competitions", []):
            c["status"] = {"type": {"state": "pre", "completed": False, "shortDetail": "Scheduled"}}
    cal = board["leagues"][0]["calendar"]
    for block in cal:
        for entry in block.get("entries", []):
            if entry["value"] == str(board["week"]["number"]) and block["value"] == "2":
                entry["startDate"] = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%MZ")
                entry["endDate"] = (now + timedelta(days=6)).strftime("%Y-%m-%dT%H:%MZ")
    sync.store_scoreboard(path, board)

    first = events[0]
    comp = first["competitions"][0]
    teams = {c["homeAway"]: c["team"]["displayName"] for c in comp["competitors"]}
    start = first["date"].replace("Z", ":00Z")
    books = {
        # Book A is generous on the home ML, book B on the away ML: an arb.
        "booka": (+150, -200, -3.5, -110, -110, 50.5, -110, -110),
        "bookb": (-190, +210, -3.0, -110, -110, 52.5, -110, -110),
        "bookc": (-175, +145, -3.5, -110, -110, 51.5, -110, -110),
        "bookd": (-180, +150, -3.5, -108, -112, 51.5, -105, -115),
    }
    data = [odds_event("evt1", teams["home"], teams["away"], start, books)]
    events_parsed = odds_api.parse_events(data)
    sync.store_odds(path, events_parsed, odds_api.Usage(remaining=450, used=50, last_cost=3), 3)
    return {"path": path, "game_id": str(first["id"]), "home": teams["home"], "away": teams["away"]}


@pytest.fixture
def config(tmp_path):
    c = Config.load(tmp_path / "config.toml")
    c.bankroll = 1000
    return c
