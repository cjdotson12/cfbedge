"""A team's record, against the spread and over/under, season by season."""

from __future__ import annotations

from statistics import mean

from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.suggester import SuggestFromList
from textual.widgets import DataTable, Footer, Input, Static

from cfbedge import db, queries


class HistoryScreen(Screen):
    AUTO_FOCUS = "#seasons"
    BINDINGS = [
        Binding("slash", "search", "Find team"),
        Binding("escape", "leave_search", "Done", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="screen-title")
        yield Static("Press / to find a team, Enter to show it. Closing lines from CFBD (CFB) and nflverse (NFL).", classes="status")
        yield Input(placeholder="Team (e.g. Ohio State)", id="team")
        yield DataTable(id="seasons", cursor_type="row", zebra_stripes=True)
        yield Static(id="empty", classes="empty")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("Season", "W-L", "ATS W-L-P", "ATS %", "Avg cover", "Over-Under-Push")
        self.watch(self.app, "data_version", lambda _: self.refresh_suggestions(), init=False)
        self.refresh_suggestions()

    def on_screen_resume(self) -> None:
        self.refresh_suggestions()

    def refresh_suggestions(self) -> None:
        league = self.app.league
        with db.connect(self.app.db_path) as conn:
            teams = [r[0] for r in conn.execute("SELECT school FROM teams WHERE league=? ORDER BY school", (league,))]
            seasons = conn.execute(
                "SELECT COUNT(*) FROM historical_lines h JOIN games g ON g.id=h.game_id WHERE g.league=?", (league,)
            ).fetchone()[0]
        box = self.query_one("#team", Input)
        box.suggester = SuggestFromList(teams, case_sensitive=False)
        box.placeholder = "Team (e.g. Kansas City Chiefs)" if league == "nfl" else "Team (e.g. Ohio State)"
        self.query_one("#title", Static).update(f"History · {self.app.league_name}   [$text-muted](l switches league)[/]")
        empty = self.query_one("#empty", Static)
        empty.display = seasons == 0
        empty.update(
            "No NFL history yet. On the Data screen (4) press h; nflverse is free and needs no key."
            if league == "nfl" else
            "No historical lines yet. Add a CFBD key (5), then backfill on the Data screen (4, h)."
        )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.show_team(event.value.strip())

    def show_team(self, name: str) -> None:
        table = self.query_one(DataTable)
        table.clear()
        with db.connect(self.app.db_path) as conn:
            row = conn.execute("SELECT school FROM teams WHERE lower(school)=lower(?)", (name,)).fetchone()
            team = row[0] if row else name
            seasons = queries.team_history(conn, team)
        for s in seasons:
            decided = s.ats_w + s.ats_l
            table.add_row(
                str(s.season),
                f"{s.wins}-{s.losses}",
                f"{s.ats_w}-{s.ats_l}-{s.ats_p}" if s.cover_margin else "",
                f"{s.ats_w / decided * 100:.0f}%" if decided else "",
                f"{mean(s.cover_margin):+.1f}" if s.cover_margin else "",
                f"{s.over}-{s.under}-{s.ou_push}" if (s.over + s.under + s.ou_push) else "",
            )
        empty = self.query_one("#empty", Static)
        empty.display = not seasons
        if not seasons:
            empty.update(f"No completed games stored for {team}.")
        else:
            table.focus()

    def action_search(self) -> None:
        self.query_one("#team", Input).focus()

    def action_leave_search(self) -> None:
        self.query_one(DataTable).focus()
