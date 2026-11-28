"""Sources, keys, credits, and the sync and backfill actions."""

from __future__ import annotations

from datetime import datetime

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Label, RichLog, Static

from cfbedge import db, leagues
from cfbedge.sources import cfbd, odds_api
from cfbedge.sync import cfbd_calls_this_month, get_meta
from cfbedge.tui import fmt
from cfbedge.tui.modals import ConfirmScreen, InputScreen

# (sync_log key, name, provides, free limit, signup URL or "")
SOURCES = [
    ("oddsapi:ncaaf", "The Odds API · CFB", "Odds from every US book", "500 credits/mo, shared", odds_api.SIGNUP_URL),
    ("oddsapi:nfl", "The Odds API · NFL", "Odds from every US book", "500 credits/mo, shared", odds_api.SIGNUP_URL),
    ("espn:ncaaf", "ESPN · CFB", "Schedule, scores, one book's line", "free, no key", ""),
    ("espn:nfl", "ESPN · NFL", "Schedule, scores, one book's line", "free, no key", ""),
    ("cfbd", "CollegeFootballData", "CFB teams, stats, ratings, history", "1,000 calls/mo", cfbd.SIGNUP_URL),
    ("nflverse", "nflverse", "NFL history, lines, team stats", "free, no key", ""),
    ("weather", "Open-Meteo", "Kickoff weather", "free, no key", ""),
]


class DataScreen(Screen):
    BINDINGS = [
        Binding("s", "app.sync_schedule_now", "Sync schedule"),
        Binding("c", "app.check_credits", "Check credits"),
        Binding("w", "app.sync_weather", "Weather"),
        Binding("t", "sync_stats", "Teams + stats"),
        Binding("h", "backfill", "Backfill"),
    ]

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="screen-title")
        yield Static(id="status", classes="status")
        yield DataTable(id="sources", cursor_type="none", zebra_stripes=True)
        yield Label("Stored", classes="section")
        yield Static(id="counts")
        yield Label("Activity", classes="section")
        yield RichLog(id="log", markup=True, wrap=True, max_lines=300)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("Source", "Provides", "Limit", "Key", "Last sync", "Detail")
        self.watch(self.app, "data_version", lambda _: self.reload(), init=False)
        self._written = self.app.activity_total - len(self.app.activity)
        self.watch(self.app, "activity_total", lambda _: self._write_activity())
        self.reload()

    def _write_activity(self) -> None:
        new = self.app.activity_total - self._written
        for line in self.app.activity[-new:] if new > 0 else []:
            self.query_one(RichLog).write(line)
        self._written = self.app.activity_total

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        c = app.colors()
        table = self.query_one(DataTable)
        table.clear()
        with db.connect(app.db_path) as conn:
            logs = {r["source"]: r for r in conn.execute("SELECT * FROM sync_log")}
            remaining = get_meta(conn, "oddsapi_remaining")
            cfbd_calls = cfbd_calls_this_month(conn)
            counts = {
                name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                for name in ("games", "odds_snapshots", "historical_lines", "team_season_stats",
                             "advanced_stats", "player_season_stats", "ratings", "weather", "venues")
            }
            spans = {}
            for league in leagues.ORDER:
                row = conn.execute(
                    "SELECT MIN(g.season), MAX(g.season) FROM historical_lines h JOIN games g ON g.id=h.game_id "
                    "WHERE g.league=?", (league,)).fetchone()
                spans[league] = f"{row[0]}–{row[1]}" if row[0] else "none"
        keys = {"oddsapi": app.config.odds_api_key, "cfbd": app.config.cfbd_api_key}
        for key, name, provides, limit, url in SOURCES:
            base = key.split(":")[0]
            if base in keys:
                key_cell = Text("set", style=c["success"]) if keys[base] else Text(f"missing: {url}", style=c["warning"])
            else:
                key_cell = Text("not needed", style=c["muted"])
            log = logs.get(key)
            if base == "oddsapi" and remaining is not None:
                limit = f"{remaining} credits left, shared"
            if key == "cfbd":
                limit = f"{cfbd_calls} of 1,000 calls used"
            table.add_row(name, provides, limit, key_cell, fmt.ago(log["last_at"] if log else None),
                          log["detail"] if log else "")
        self.query_one("#title", Static).update(
            f"Data · t and h act on {app.league_name} (l switches)")
        self.query_one("#status", Static).update(app.status_line(long=True))
        self.query_one("#counts", Static).update(
            f"{counts['games']:,} games · {counts['odds_snapshots']:,} price changes · "
            f"{counts['historical_lines']:,} historical lines (CFB {spans['ncaaf']}, NFL {spans['nfl']}) · "
            f"{counts['team_season_stats'] + counts['advanced_stats']:,} team stats · "
            f"{counts['player_season_stats']:,} player stats · {counts['ratings']:,} ratings · "
            f"{counts['weather']:,} weather · {counts['venues']:,} venues"
        )

    def _need_cfbd(self) -> bool:
        if not self.app.config.cfbd_api_key:
            self.app.notify("Add a CollegeFootballData key first (press 5).", severity="warning")
            return False
        return True

    def action_sync_stats(self) -> None:
        if self.app.league == "nfl":
            season = self.app.current_season("nfl")

            def go_nfl(ok: bool | None) -> None:
                if ok:
                    self.app.sync_nfl([season])

            self.app.push_screen(ConfirmScreen(
                "Sync NFL games and stats",
                f"Download the {season} NFL games, closing lines and team stats from nflverse?\n\n"
                "Free, no key, no call limit (about 2 MB).",
            ), go_nfl)
            return
        if not self._need_cfbd():
            return
        season = self.app.current_season()
        message = (f"Fetch FBS teams, venues and the {season} season (games, lines, team, advanced and player "
                   f"stats, SP+/Elo/FPI/talent) from CollegeFootballData?\n\nAbout 11 of your 1,000 monthly calls.")

        def go(ok: bool | None) -> None:
            if ok:
                self.app.sync_cfbd([season], reference=True, force=True)

        self.app.push_screen(ConfirmScreen("Sync teams and stats", message), go)

    def action_backfill(self) -> None:
        nfl = self.app.league == "nfl"
        if not nfl and not self._need_cfbd():
            return
        last = self.app.current_season() - 1

        def go(value: str | None) -> None:
            if not value:
                return
            try:
                if "-" in value:
                    a, b = (int(x) for x in value.split("-", 1))
                else:
                    a = b = int(value)
            except ValueError:
                self.app.notify("Use a year or a range like 2014-2025.", severity="error")
                return
            years = list(range(min(a, b), max(a, b) + 1))
            if not all(1990 <= y <= datetime.now().year + 1 for y in years):
                self.app.notify("Years must be between 1990 and next year.", severity="error")
                return
            calls = len(years) * 9

            def confirmed(ok: bool | None) -> None:
                if ok:
                    if nfl:
                        self.app.sync_nfl(years)
                    else:
                        self.app.sync_cfbd(years, reference=True)

            if nfl:
                self.app.push_screen(ConfirmScreen(
                    "Backfill NFL history",
                    f"Download {len(years)} NFL season(s), {years[0]}–{years[-1]}, from nflverse: games, closing "
                    f"lines, kickoff weather and team stats. Free, no key. Lines go back to 1999.",
                ), confirmed)
                return
            self.app.push_screen(
                ConfirmScreen(
                    "Backfill history",
                    f"Fetch {len(years)} season(s), {years[0]}–{years[-1]}: at most {calls + 2} CollegeFootballData "
                    f"calls (seasons already stored are skipped). Betting lines start around 2013.",
                ),
                confirmed,
            )

        source = "nflverse (free)" if nfl else "CollegeFootballData"
        self.app.push_screen(
            InputScreen(f"Backfill {self.app.league_name} seasons", f"{2010 if nfl else 2014}-{last}", "2014-2025",
                        f"Seasons to fetch from {source}, as one year or a range."),
            go,
        )
