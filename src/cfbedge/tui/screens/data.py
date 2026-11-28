"""Sources, keys, credits, and the sync and backfill actions."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Label, RichLog, Static

from cfbedge import db, leagues, queries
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
        yield Label("Stored on this computer", classes="section")
        yield DataTable(id="storage", cursor_type="none", zebra_stripes=True)
        yield Static(id="counts", classes="muted")
        yield Label("Activity", classes="section")
        yield RichLog(id="log", markup=True, wrap=True, max_lines=300)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#sources", DataTable).add_columns("Source", "Provides", "Limit", "Key", "Last sync", "Detail")
        storage = self.query_one("#storage", DataTable)
        storage.add_column("What", width=32)
        for name in ("Rows", "CFB", "NFL"):
            storage.add_column(name, key=name)
        storage.add_column("Seasons")
        storage.add_column("Size")
        self._storage_at = 0.0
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
        self._storage_at = 0.0
        self.reload()

    def reload(self) -> None:
        app = self.app
        c = app.colors()
        table = self.query_one("#sources", DataTable)
        table.clear()
        with db.connect(app.db_path) as conn:
            logs = {r["source"]: r for r in conn.execute("SELECT * FROM sync_log")}
            remaining = get_meta(conn, "oddsapi_remaining")
            cfbd_calls = cfbd_calls_this_month(conn)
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
        # Counting every table takes a moment on a big database, so the
        # summary refreshes in the background at most every 30 seconds.
        if time.monotonic() - self._storage_at > 30:
            self._storage_at = time.monotonic()
            self.load_storage()

    @work(thread=True, exclusive=True, group="storage")
    def load_storage(self) -> None:
        path = self.app.db_path
        with db.connect(path) as conn:
            kinds = queries.storage_summary(conn)
        files = {suffix: (path.parent / (path.name + suffix)) for suffix in ("", "-wal")}
        on_disk = sum(f.stat().st_size for f in files.values() if f.exists())
        self.app.call_from_thread(self._show_storage, kinds, on_disk)

    def _show_storage(self, kinds: list[queries.StoredKind], on_disk: int) -> None:
        c = self.app.colors()
        table = self.query_one("#storage", DataTable)
        table.clear()
        biggest = max((k.size or 0 for k in kinds), default=0)

        def n(v):
            return Text("" if v is None else f"{v:,}" if v else "–", justify="right",
                        style=c["muted"] if not v else "")

        for k in kinds:
            size = Text(human_bytes(k.size) if k.size is not None else "", justify="right",
                        style=f"bold {c['warning']}" if k.size and k.size == biggest else "")
            table.add_row(k.label, n(k.rows), n(k.cfb), n(k.nfl), k.seasons, size)
        rows = sum(k.rows for k in kinds)
        self.query_one("#counts", Static).update(
            f"  {rows:,} rows · {human_bytes(on_disk)} on disk in {tilde(self.app.db_path)}")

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
            calls = len(years) * 10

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


def human_bytes(n: int | None) -> str:
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def tilde(path) -> str:
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home):] if text.startswith(home + "/") else text
