"""Match team names across ESPN, CFBD, nflverse and The Odds API.

College games are stored under the school name ("Alabama", "Miami (OH)");
ESPN and CFBD give it directly, while The Odds API gives school plus mascot
("Alabama Crimson Tide"). NFL games are stored under the full name ("Kansas
City Chiefs"), which ESPN and The Odds API share. Every spelling seen is
normalized and recorded as an alias, per league, so later lookups are exact.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata


def normalize(name: str) -> str:
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("&", " and ").replace("'", "").replace("’", "")
    text = re.sub(r"\bst\.?(?=\s|$)", "state", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def add_alias(conn: sqlite3.Connection, alias: str, school: str, league: str = "ncaaf") -> None:
    if alias:
        conn.execute(
            "INSERT OR REPLACE INTO team_aliases (league, alias, school) VALUES (?, ?, ?)",
            (league, normalize(alias), school),
        )


class TeamMatcher:
    """Resolves a name to a school, from aliases first and then by shape."""

    def __init__(self, aliases: dict[str, str], schools: list[str]):
        self.aliases = dict(aliases)
        self.schools = sorted(set(schools), key=lambda s: -len(normalize(s)))
        self._normalized = {normalize(s): s for s in self.schools}

    @classmethod
    def from_db(cls, conn: sqlite3.Connection, league: str = "ncaaf") -> "TeamMatcher":
        aliases = {r["alias"]: r["school"] for r in
                   conn.execute("SELECT alias, school FROM team_aliases WHERE league=?", (league,))}
        schools = [r[0] for r in conn.execute(
            "SELECT DISTINCT home FROM games WHERE league=? UNION SELECT DISTINCT away FROM games WHERE league=?",
            (league, league))]
        schools += [r[0] for r in conn.execute("SELECT school FROM teams WHERE league=?", (league,))]
        return cls(aliases, [s for s in schools if s])

    def resolve(self, name: str) -> str | None:
        key = normalize(name)
        if key in self.aliases:
            return self.aliases[key]
        if key in self._normalized:
            return self._normalized[key]
        # "Alabama Crimson Tide" starts with the school "Alabama". Longest
        # school first, so "Miami (OH) RedHawks" beats "Miami".
        for school in self.schools:
            ns = normalize(school)
            if key.startswith(ns + " "):
                return school
        close = difflib.get_close_matches(key, list(self._normalized), n=1, cutoff=0.88)
        return self._normalized[close[0]] if close else None
