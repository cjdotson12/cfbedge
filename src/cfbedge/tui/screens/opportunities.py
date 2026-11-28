"""Every arbitrage, +EV line and middle on the upcoming slate."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Static

from cfbedge import db, leagues, queries
from cfbedge.tui import fmt


class OpportunitiesScreen(Screen):
    AUTO_FOCUS = "#opps"
    BINDINGS = [
        Binding("a", "toggle('arb')", "Arbs"),
        Binding("e", "toggle('ev')", "+EV"),
        Binding("m", "toggle('mid')", "Middles"),
        # On this screen l cycles All, CFB, NFL instead of only flipping between leagues.
        Binding("l", "cycle_league", "All/CFB/NFL"),
        Binding("enter", "open", "Open game", show=False),
    ]

    def __init__(self):
        super().__init__()
        self.show = {"arb": True, "ev": True, "mid": True}
        # None shows both leagues.
        self.league: str | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="screen-title")
        yield Static(id="status", classes="status")
        yield DataTable(id="opps", cursor_type="row", zebra_stripes=True)
        yield Static(id="empty", classes="empty")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("Type", "Edge", "League", "Game", "Kickoff", "Bet", "Paired with",
                                              "Detail", "Age")
        self.watch(self.app, "data_version", lambda _: self.reload(), init=False)
        self.reload()

    def on_screen_resume(self) -> None:
        self.reload()

    def reload(self) -> None:
        app = self.app
        c = app.colors()
        table = self.query_one(DataTable)
        table.clear()
        with db.connect(app.db_path) as conn:
            summaries = queries.summaries(conn, queries.upcoming_games(conn, league=self.league), app.config)
        shown = leagues.name(self.league) if self.league else "CFB and NFL"
        self.query_one("#title", Static).update(
            f"Opportunities · {shown}, next 8 days   [$text-muted](l: all / CFB / NFL)[/]")
        rows = []
        for s in summaries:
            g = s.game
            lg = leagues.name(g["league"])
            if self.show["arb"]:
                for a in s.arbs:
                    l1, l2 = a.legs
                    seen = min(l1.quote.seen, l2.quote.seen)
                    rows.append((2, a.profit_pct, [
                        Text("ARB", style=f"bold {c['success']}"),
                        Text(fmt.pct(a.profit_pct, 2) + (" verify" if a.profit_pct > fmt.SUSPECT["arb"] else ""),
                             style=f"bold {c['success']}"),
                        lg, fmt.matchup(g), fmt.kickoff(g["start_time"]),
                        f"{fmt.bet(g, l1.quote)}  ${l1.stake:,.2f}",
                        f"{fmt.bet(g, l2.quote)}  ${l2.stake:,.2f}",
                        f"profit ${a.profit:,.2f} on ${app.config.bankroll:,.0f}",
                        self._age(seen, c),
                    ], g["id"]))
            if self.show["ev"]:
                for e in s.evs:
                    rows.append((1, e.ev, [
                        Text("+EV", style=f"bold {c['primary']}"),
                        Text(fmt.pct(e.ev) + (" verify" if e.ev > fmt.SUSPECT["ev"] else ""), style=c["primary"]),
                        lg, fmt.matchup(g), fmt.kickoff(g["start_time"]),
                        fmt.bet(g, e.quote),
                        "",
                        f"fair {fmt.pct(e.fair_prob)}, 1/4 Kelly ${app.config.bankroll * e.kelly / 4:,.2f}",
                        self._age(e.quote.seen, c),
                    ], g["id"]))
            if self.show["mid"]:
                for m in s.middles:
                    seen = min(m.first.seen, m.second.seen)
                    rows.append((0, len(m.hits) + m.miss_return, [
                        Text("MIDDLE", style=f"bold {c['secondary']}"),
                        Text(f"{len(m.hits)} pt", style=c["secondary"]),
                        lg, fmt.matchup(g), fmt.kickoff(g["start_time"]),
                        fmt.bet(g, m.first), fmt.bet(g, m.second),
                        f"both win if {fmt.middle_window(g, m)}; miss {m.miss_return:+.2f}u",
                        self._age(seen, c),
                    ], g["id"]))
        rows.sort(key=lambda r: (-r[0], -r[1]))
        for i, (_, _, cells, gid) in enumerate(rows):
            table.add_row(*cells, key=f"{gid}|{i}")

        counts = {k: sum(1 for r in rows if r[0] == v) for k, v in (("arb", 2), ("ev", 1), ("mid", 0))}
        flags = "  ".join(
            f"[b]{label} [/]{counts[k] if self.show[k] else 'hidden'}"
            for k, label in (("arb", "a Arbs"), ("ev", "e +EV"), ("mid", "m Middles"))
        )
        self.query_one("#status", Static).update(
            f"{flags}   ·   bankroll ${app.config.bankroll:,.0f}   ·   {app.status_line()}"
        )
        empty = self.query_one("#empty", Static)
        no_odds = not any(s.books for s in summaries)
        empty.display = not rows
        empty.update(
            "No odds for upcoming games yet. Press r to pull prices from every book."
            if no_odds else "Nothing right now. Arbs are rare and short-lived; prices refresh on the credit budget."
        )

    def _age(self, seen: str, c: dict) -> Text:
        minutes = fmt.age_minutes(seen)
        stale = minutes is not None and minutes > self.app.config.stale_minutes
        return Text(fmt.age(seen) + (" stale" if stale else ""), style=c["warning"] if stale else c["muted"])

    def action_cycle_league(self) -> None:
        order = [None, *leagues.ORDER]
        self.league = order[(order.index(self.league) + 1) % len(order)]
        if self.league:
            # Keep the Board and History on the league picked here.
            self.app.set_league(self.league)
        else:
            self.app.notify("Showing CFB and NFL", timeout=2)
            self.reload()

    def action_toggle(self, kind: str) -> None:
        self.show[kind] = not self.show[kind]
        self.reload()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self.app.open_game(event.row_key.value.split("|")[0])

    def action_open(self) -> None:
        table = self.query_one(DataTable)
        if table.row_count:
            key = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key.value
            self.app.open_game(key.split("|")[0])
