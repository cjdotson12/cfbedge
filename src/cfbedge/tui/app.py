"""The cfbedge terminal app."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from textual import work
from textual.app import App
from textual.binding import Binding
from textual.app import ScreenStackError
from textual.reactive import reactive

from cfbedge import budget, db, leagues, queries, sync
from cfbedge.config import Config
from cfbedge.sources.http import iso, parse_time
from cfbedge.tui import fmt
from cfbedge.tui.modals import ConfirmScreen, HelpScreen, InputScreen
from cfbedge.tui.omarchy_theme import ThemeWatcher, build_theme, colors_path, read_colors
from cfbedge.tui.screens.board import BoardScreen
from cfbedge.tui.screens.data import DataScreen
from cfbedge.tui.screens.game import GameScreen
from cfbedge.tui.screens.history import HistoryScreen
from cfbedge.tui.screens.opportunities import OpportunitiesScreen
from cfbedge.tui.screens.settings import SettingsScreen

# ESPN is free, so the slate and scores refresh often; live games more so.
SCHEDULE_EVERY = timedelta(minutes=10)
SCHEDULE_LIVE_EVERY = timedelta(minutes=2)
WEATHER_EVERY = timedelta(hours=3)


class CFBEdge(App):
    TITLE = "cfbedge"
    CSS_PATH = "app.tcss"
    MODES = {
        "board": BoardScreen,
        "opportunities": OpportunitiesScreen,
        "history": HistoryScreen,
        "data": DataScreen,
        "settings": SettingsScreen,
    }
    DEFAULT_MODE = "board"
    BINDINGS = [
        Binding("1", "switch_mode('board')", "Board"),
        Binding("2", "switch_mode('opportunities')", "Opportunities"),
        Binding("3", "switch_mode('history')", "History"),
        Binding("4", "switch_mode('data')", "Data"),
        Binding("5", "switch_mode('settings')", "Settings"),
        Binding("l", "switch_league", "CFB/NFL"),
        Binding("r", "refresh_odds", "Refresh odds"),
        Binding("b", "bankroll", "Bankroll", show=False),
        Binding("question_mark", "help", "Help"),
        Binding("q", "quit", "Quit"),
    ]

    data_version: reactive[int] = reactive(0)
    activity_total: reactive[int] = reactive(0)

    def __init__(self, config: Config | None = None, db_path: Path | None = None,
                 theme_path: Path | None = None, background: bool = True):
        super().__init__()
        self.config = config or Config.load()
        self.db_path = db.init(db_path)
        self.league = self.config.league if self.config.league in leagues.LEAGUES else leagues.NCAAF.key
        self._week_index: dict[str, int | None] = {}
        self.activity: list[str] = []
        self._theme_watcher = ThemeWatcher(theme_path or colors_path())
        self._theme_flip = False
        self._background = background
        self._last_schedule: datetime | None = None
        self._last_weather: datetime | None = None
        self._odds_running = False

    # ------------------------------------------------------------ theme

    def on_mount(self) -> None:
        self._apply_theme()
        self.set_interval(2.0, self._check_theme)
        if self._background:
            for league in leagues.ORDER:
                self.sync_schedule(league=league, quiet=True)
            self.set_interval(60.0, self._tick)
            if not (self.config.odds_api_key or self.config.cfbd_api_key):
                self.notify("Add your free Odds API and CFBD keys in Settings (5) to see every book and stats.",
                            timeout=10)
            elif self.config.odds_api_key:
                self.action_check_credits(quiet=True)

    def _check_theme(self) -> None:
        if self._theme_watcher.changed():
            self._apply_theme()

    def _apply_theme(self) -> None:
        self._theme_watcher.changed()
        # Re-registering under the active name doesn't repaint, so alternate.
        self._theme_flip = not self._theme_flip
        name = "omarchy-a" if self._theme_flip else "omarchy-b"
        self.register_theme(build_theme(read_colors(self._theme_watcher.path), name))
        self.theme = name
        self.data_changed()

    def colors(self) -> dict[str, str]:
        """Theme colors as hex, for Rich text inside tables."""
        t = self.current_theme
        muted = (t.variables or {}).get("text-muted", t.foreground or "#888888")
        return {
            "primary": t.primary, "secondary": t.secondary or t.primary, "accent": t.accent or t.primary,
            "success": t.success or "green", "warning": t.warning or "yellow", "error": t.error or "red",
            "foreground": t.foreground or "white", "background": t.background or "black", "muted": muted,
        }

    def clear_selection(self) -> None:
        # Textual 8 catches NoScreen here, but while the first mode's screen is
        # still mounting `self.screen` raises ScreenStackError instead, and an
        # Input mounting on that screen crashes the app in a real terminal.
        try:
            super().clear_selection()
        except ScreenStackError:
            pass

    # ------------------------------------------------------------ state

    def data_changed(self) -> None:
        self.data_version += 1

    def record(self, line: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.activity.append(f"[dim]{stamp}[/] {line}")
        del self.activity[:-300]
        self.activity_total += 1

    @property
    def week_index(self) -> int | None:
        """The week the board shows, remembered per league."""
        return self._week_index.get(self.league)

    @week_index.setter
    def week_index(self, value: int | None) -> None:
        self._week_index[self.league] = value

    @property
    def league_name(self) -> str:
        return leagues.name(self.league)

    def current_season(self, league: str | None = None) -> int:
        with db.connect(self.db_path) as conn:
            season = sync.get_meta(conn, sync.season_key(league or self.league))
        return int(season or datetime.now().year)

    def last_odds_pull(self, league: str) -> str | None:
        with db.connect(self.db_path) as conn:
            return conn.execute(
                "SELECT MAX(at) FROM api_usage WHERE source='oddsapi' AND endpoint=?", (f"odds:{league}",)
            ).fetchone()[0]

    def plan(self, league: str | None = None) -> budget.Plan:
        """This league's refresh plan on its share of the credits: the usable
        credits split evenly between auto-refreshed leagues with games ahead."""
        league = league or self.league
        with db.connect(self.db_path) as conn:
            remaining = sync.get_meta(conn, "oddsapi_remaining")
            kickoffs = {l: queries.upcoming_kickoffs(conn, league=l) for l in leagues.ORDER}
        active = [l for l in self.config.auto_leagues if kickoffs.get(l)]
        share = remaining
        if remaining is not None and len(active) > 1 and league in active:
            reserve = self.config.credit_reserve
            share = reserve + max(0, remaining - reserve) // len(active)
        return budget.plan(datetime.now(timezone.utc), share, self.config.credit_reserve, self.config.refresh_cost,
                           kickoffs.get(league, []), parse_time(self.last_odds_pull(league)), league)

    def status_line(self, long: bool = False) -> str:
        if not self.config.odds_api_key:
            return f"{self.league_name} · odds from ESPN's single book only (add an Odds API key in Settings, 5)"
        with db.connect(self.db_path) as conn:
            remaining = sync.get_meta(conn, "oddsapi_remaining")
        last = self.last_odds_pull(self.league)
        p = self.plan()
        parts = [self.league_name, f"{remaining if remaining is not None else '?'} credits",
                 f"odds pulled {fmt.ago(last)}"]
        if not self.config.auto_refresh or self.league not in self.config.auto_leagues:
            parts.append("auto refresh off")
        elif p.next_at:
            parts.append(f"next auto pull {p.next_at.astimezone():%a %-I:%M %p}")
        else:
            parts.append(f"auto paused: {p.reason}")
        if long:
            auto = ", ".join(leagues.name(l) for l in self.config.auto_leagues) or "none"
            parts.append(f"{self.config.refresh_cost} credits per pull, {self.config.credit_reserve} held in reserve,"
                         f" auto: {auto}")
        return " · ".join(parts)

    # ------------------------------------------------------------ periodic work

    def _tick(self) -> None:
        now = datetime.now(timezone.utc)
        with db.connect(self.db_path) as conn:
            live = conn.execute(
                "SELECT COUNT(*) FROM games WHERE start_time <= ? AND COALESCE(completed,0)=0 AND start_time >= ?",
                (iso(now), iso(now - timedelta(hours=5))),
            ).fetchone()[0]
        every = SCHEDULE_LIVE_EVERY if live else SCHEDULE_EVERY
        if not self._last_schedule or now - self._last_schedule >= every:
            self._last_schedule = now
            for league in leagues.ORDER:
                self.sync_schedule(league=league, quiet=True)
        if not self._last_weather or now - self._last_weather >= WEATHER_EVERY:
            self._last_weather = now
            self.action_sync_weather(quiet=True)
        if self.config.auto_refresh and self.config.odds_api_key and not self._odds_running:
            for league in self.config.auto_leagues:
                p = self.plan(league)
                if p.next_at and p.next_at <= now:
                    self.refresh_odds_worker(league, auto=True)
                    break  # one pull per tick; the other league's turn comes next minute
        self.data_changed()

    # ------------------------------------------------------------ workers

    @work(thread=True, group="schedule")
    def sync_schedule(self, season: int | None = None, week: int | None = None,
                      season_type: str | None = None, quiet: bool = False, league: str | None = None) -> None:
        league = league or self.league
        result = sync.sync_schedule(self.db_path, season, week, season_type, league=league)
        self.call_from_thread(self._finished, f"ESPN {leagues.name(league)}", result, quiet)

    def action_sync_schedule_now(self) -> None:
        self.sync_schedule()

    @work(thread=True, exclusive=True, group="odds")
    def refresh_odds_worker(self, league: str, auto: bool = False) -> None:
        self._odds_running = True
        try:
            result = sync.sync_odds(self.config, self.db_path, league=league)
        finally:
            self._odds_running = False
        label = f"{leagues.name(league)} odds" + (" (auto)" if auto else "")
        self.call_from_thread(self._finished, label, result, False)
        if result.ok:
            # New odds deserve fresh weather for the same games.
            sync.sync_weather(self.db_path)
            self.call_from_thread(self.data_changed)

    @work(thread=True, group="credits")
    def action_check_credits(self, quiet: bool = False) -> None:
        if not self.config.odds_api_key:
            self.call_from_thread(self.notify, "Add an Odds API key in Settings (5).", severity="warning")
            return
        result = sync.check_credits(self.config, self.db_path)
        self.call_from_thread(self._finished, "Credits", result, quiet)

    @work(thread=True, group="weather")
    def action_sync_weather(self, quiet: bool = False) -> None:
        result = sync.sync_weather(self.db_path)
        self.call_from_thread(self._finished, "Weather", result, quiet)

    @work(thread=True, exclusive=True, group="cfbd")
    def sync_cfbd(self, years: list[int], reference: bool = False, force: bool = False) -> None:
        if reference:
            r = sync.sync_reference(self.config, max(years), self.db_path)
            self.call_from_thread(self._finished, "CFBD teams", r, False)
            if not r.ok:
                return
        parts = sync.SEASON_PARTS
        for year in years:
            current = year >= self.current_season()
            r = sync.sync_season(self.config, year, self.db_path, parts=parts, force=force or current)
            if r.details.get("skipped"):
                # CFBD timed out on it once; don't wait on it again for every season.
                parts = tuple(p for p in parts if p not in r.details["skipped"])
            self.call_from_thread(self._finished, f"CFBD {year}", r, True)
            if not r.ok:
                self.call_from_thread(self.notify, r.message, severity="error")
                return
            if not current:
                sync.sync_weather(self.db_path, season=year, league="ncaaf")
        self.call_from_thread(self.notify, f"CollegeFootballData sync finished ({len(years)} season(s)).")

    @work(thread=True, exclusive=True, group="nflverse")
    def sync_nfl(self, years: list[int]) -> None:
        result = sync.sync_nfl_history(self.db_path, years)
        self.call_from_thread(self._finished, "nflverse", result, False)

    def _finished(self, label: str, result: sync.Result, quiet: bool) -> None:
        mark = "[green]✓[/]" if result.ok else "[red]✗[/]"
        self.record(f"{mark} {label}: {result.message}")
        if not result.ok:
            self.notify(f"{label}: {result.message}", severity="error", timeout=8)
        elif not quiet:
            self.notify(f"{label}: {result.message}")
        self.data_changed()

    # ------------------------------------------------------------ actions

    def action_refresh_odds(self) -> None:
        if not self.config.odds_api_key:
            self.notify("Add a free Odds API key in Settings (5) to pull every book's prices.", severity="warning")
            return
        with db.connect(self.db_path) as conn:
            remaining = sync.get_meta(conn, "oddsapi_remaining")
        cost = self.config.refresh_cost
        league = self.league
        left = f"{remaining} left" if remaining is not None else "remaining count unknown"
        message = (f"Pull current odds for every upcoming {leagues.name(league)} game from every US book?\n\n"
                   f"Costs {cost} credits ({left} this month, shared by both leagues).")

        def go(ok: bool | None) -> None:
            if ok:
                self.refresh_odds_worker(league)

        self.push_screen(ConfirmScreen(f"Refresh {leagues.name(league)} odds", message), go)

    def action_switch_league(self) -> None:
        order = leagues.ORDER
        self.set_league(order[(order.index(self.league) + 1) % len(order)])

    def set_league(self, league: str) -> None:
        self.league = league
        self.config.league = self.league
        try:
            self.config.save()
        except OSError:
            pass  # remembering the league is a convenience; the switch still applies
        self.notify(f"Showing {self.league_name}", timeout=2)
        self.data_changed()

    def action_bankroll(self) -> None:
        def go(value: str | None) -> None:
            if value is None:
                return
            try:
                amount = float(value.replace("$", "").replace(",", ""))
                if amount <= 0:
                    raise ValueError
            except ValueError:
                self.notify("Bankroll must be a positive number.", severity="error")
                return
            self.config.bankroll = amount
            self.config.save()
            self.data_changed()

        self.push_screen(InputScreen("Bankroll", f"{self.config.bankroll:g}", "1000",
                                     "Used to size arbitrage stakes and Kelly amounts."), go)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def open_game(self, game_id: str) -> None:
        self.push_screen(GameScreen(game_id))


def run() -> int:
    CFBEdge().run()
    return 0
