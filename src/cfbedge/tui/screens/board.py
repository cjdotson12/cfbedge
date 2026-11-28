"""This week's slate with the best prices and signal badges."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Input, Static

from cfbedge import db, queries
from cfbedge.analysis.odds_math import fmt_american, fmt_point
from cfbedge.tui import fmt


class BoardScreen(Screen):
    AUTO_FOCUS = "#board"
    BINDINGS = [
        Binding("left_square_bracket", "week(-1)", "Prev week"),
        Binding("right_square_bracket", "week(1)", "Next week"),
        Binding("slash", "filter", "Filter"),
        Binding("escape", "clear_filter", "Clear filter", show=False),
        Binding("enter", "open", "Open game", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="screen-title")
        yield Static(id="status", classes="status")
        yield Input(placeholder="Filter by team or conference", id="filter", classes="hidden")
        table = DataTable(id="board", cursor_type="row", zebra_stripes=True)
        yield table
        yield Static(id="empty", classes="empty")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        # Signals sit early so they stay visible in a half-width tiled window.
        table.add_columns("Kickoff", "Matchup", "Spread", "Total", "Signals", "Away ML", "Home ML", "Wx",
                          "Books", "Score")
        self.watch(self.app, "data_version", lambda _: self.reload(), init=False)
        self.reload()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        table = self.query_one(DataTable)
        filter_text = self.query_one("#filter", Input).value.strip().lower()
        selected = None
        if table.row_count and table.cursor_row is not None:
            try:
                selected = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key.value
            except Exception:
                selected = None
        table.clear()
        c = app.colors()
        with db.connect(app.db_path) as conn:
            weeks = queries.weeks(conn, app.league)
            if weeks:
                if app.week_index is None or app.week_index >= len(weeks):
                    app.week_index = queries.current_week_index(weeks)
                week = weeks[app.week_index]
                games = queries.games_between(conn, week.start, week.end, app.league)
                kind = "Postseason" if week.season_type == "postseason" else "Regular season"
                title = (f"{app.league_name} · {week.season} {kind} · {week.label} · "
                         f"{fmt.date_range(week.start, week.end)}   [$text-muted](l switches league)[/]")
            else:
                games = queries.upcoming_games(conn, league=app.league)
                title = f"{app.league_name} · Upcoming games"
            summaries = queries.summaries(conn, games, app.config)
        self.query_one("#title", Static).update(title)
        self.query_one("#status", Static).update(app.status_line())

        shown = 0
        for s in summaries:
            g = s.game
            if filter_text:
                hay = " ".join(str(g[k] or "") for k in ("home", "away", "home_conf", "away_conf", "home_abbr", "away_abbr")).lower()
                if filter_text not in hay:
                    continue
            badges = Text()
            if s.arbs:
                badges.append(" ARB ", style=f"bold {c['background']} on {c['success']}")
                badges.append(" ")
            if s.evs:
                badges.append(f"+EV{len(s.evs)}", style=f"bold {c['primary']}")
                badges.append(" ")
            if s.middles:
                badges.append(f"MID{len(s.middles)}", style=f"bold {c['secondary']}")
                badges.append(" ")
            if s.big_move:
                badges.append("MOVE", style=f"bold {c['warning']}")
            stale = s.age_minutes is not None and s.age_minutes > app.config.stale_minutes
            total = f"{fmt_point(s.total, signed=False)}" if s.total is not None else ""
            away_ml = s.best.get(("h2h", "away"))
            home_ml = s.best.get(("h2h", "home"))
            books = Text(str(s.books or ""), style=c["warning"] if stale else "")
            table.add_row(
                fmt.kickoff(g["start_time"]),
                Text(fmt.matchup(g), style="bold" if not g["completed"] else c["muted"]),
                fmt.spread_text(g, s.spread),
                total,
                badges,
                fmt_american(away_ml.price) if away_ml else "",
                fmt_american(home_ml.price) if home_ml else "",
                fmt.weather_short(g),
                books,
                fmt.score(g),
                key=g["id"],
            )
            shown += 1
        empty = self.query_one("#empty", Static)
        if not summaries:
            empty.update("No games stored for this week yet. Syncing from ESPN…" if weeks else
                         f"No {app.league_name} games yet. The schedule syncs from ESPN on start; "
                         "press 4 then s to sync now.")
            empty.display = True
        elif not shown:
            empty.update("No games match the filter.")
            empty.display = True
        else:
            empty.display = False
        if selected:
            try:
                table.move_cursor(row=table.get_row_index(selected))
            except Exception:
                pass

    def action_week(self, delta: int) -> None:
        with db.connect(self.app.db_path) as conn:
            weeks = queries.weeks(conn, self.app.league)
        if not weeks:
            return
        current = self.app.week_index if self.app.week_index is not None else queries.current_week_index(weeks)
        self.app.week_index = max(0, min(len(weeks) - 1, current + delta))
        week = weeks[self.app.week_index]
        self.reload()
        self.app.sync_schedule(week.season, week.week, week.season_type, quiet=True, league=self.app.league)

    def action_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.remove_class("hidden")
        box.focus()

    def action_clear_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.value = ""
        box.add_class("hidden")
        self.query_one(DataTable).focus()
        self.reload()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.reload()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.query_one(DataTable).focus()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.app.open_game(event.row_key.value)

    def action_open(self) -> None:
        table = self.query_one(DataTable)
        if table.row_count:
            key = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key.value
            self.app.open_game(key)
