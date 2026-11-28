"""The leagues cfbedge covers and where each one's data comes from."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    key: str  # stored on every game: 'ncaaf' or 'nfl'
    name: str  # shown in the app
    espn_path: str
    espn_groups: int | None  # ESPN group filter (80 = FBS)
    odds_sport: str  # The Odds API sport key


NCAAF = League("ncaaf", "CFB", "football/college-football", 80, "americanfootball_ncaaf")
NFL = League("nfl", "NFL", "football/nfl", None, "americanfootball_nfl")

LEAGUES: dict[str, League] = {NCAAF.key: NCAAF, NFL.key: NFL}
ORDER = [NCAAF.key, NFL.key]


def get(key: str) -> League:
    try:
        return LEAGUES[key]
    except KeyError:
        raise ValueError(f"unknown league {key!r}; use one of {', '.join(ORDER)}") from None


def name(key: str | None) -> str:
    return LEAGUES[key].name if key in LEAGUES else (key or "")
