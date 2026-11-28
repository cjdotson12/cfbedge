"""User settings and file locations.

Keys live in ~/.config/cfbedge/config.toml (mode 600). Environment variables
CFBEDGE_ODDS_API_KEY and CFBEDGE_CFBD_API_KEY override the file, which is
handy for scripts and keeps keys out of shell history.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path


def _xdg(var: str, default: str) -> Path:
    value = os.environ.get(var)
    return Path(value) if value else Path.home() / default


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "cfbedge"


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share") / "cfbedge"


@dataclass
class Config:
    odds_api_key: str = ""
    cfbd_api_key: str = ""
    bankroll: float = 1000.0
    # A line counts as +EV when its expected value beats the no-vig consensus
    # by at least this fraction (0.02 = 2%).
    ev_threshold: float = 0.02
    # Odds API credits never spent by automatic refreshes, kept for manual ones.
    credit_reserve: int = 30
    auto_refresh: bool = True
    # Leagues whose odds refresh automatically; they share the monthly credits.
    auto_leagues: list[str] = field(default_factory=lambda: ["ncaaf", "nfl"])
    # The league the app opens on.
    league: str = "ncaaf"
    # Player prop types pulled per game on request; each costs 1 credit.
    prop_markets: list[str] = field(default_factory=lambda: [
        "player_pass_yds", "player_rush_yds", "player_reception_yds", "player_receptions", "player_anytime_td"])
    regions: str = "us"
    markets: str = "h2h,spreads,totals"
    # When any of these books are present, the fair price comes from them alone.
    sharp_books: list[str] = field(default_factory=lambda: ["pinnacle", "lowvig", "betonlineag"])
    # Odds older than this many minutes are marked stale in the app.
    stale_minutes: int = 90
    path: Path | None = field(default=None, repr=False, compare=False)

    @property
    def refresh_cost(self) -> int:
        """Credits one /odds call costs: markets times regions."""
        markets = [m for m in self.markets.split(",") if m.strip()]
        regions = [r for r in self.regions.split(",") if r.strip()]
        return max(1, len(markets) * len(regions))

    @property
    def props_cost(self) -> int:
        """At most this many credits for one game's props: prop types times
        regions. Types no book offers yet cost nothing."""
        regions = [r for r in self.regions.split(",") if r.strip()]
        return max(1, len(self.prop_markets) * len(regions))

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or config_dir() / "config.toml"
        values: dict = {}
        if path.exists():
            with path.open("rb") as f:
                values = tomllib.load(f)
        known = {f.name for f in fields(cls)} - {"path"}
        config = cls(**{k: v for k, v in values.items() if k in known})
        config.path = path
        config.odds_api_key = os.environ.get("CFBEDGE_ODDS_API_KEY", config.odds_api_key)
        config.cfbd_api_key = os.environ.get("CFBEDGE_CFBD_API_KEY", config.cfbd_api_key)
        return config

    def save(self) -> None:
        path = self.path or config_dir() / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# cfbedge settings. Keys are secrets: keep this file private.\n"]
        for f in fields(self):
            if f.name == "path":
                continue
            value = getattr(self, f.name)
            if isinstance(value, bool):
                rendered = "true" if value else "false"
            elif isinstance(value, (int, float)):
                rendered = repr(value)
            else:
                # JSON strings and string arrays are valid TOML.
                rendered = json.dumps(value)
            lines.append(f"{f.name} = {rendered}\n")
        # Write beside the target and rename, so a crash never leaves half a file.
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
