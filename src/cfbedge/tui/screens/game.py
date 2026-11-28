"""One game: every book's prices, signals, movement, teams and history."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Label, Sparkline, Static

from cfbedge import db, leagues, queries
from cfbedge.analysis import movement
from cfbedge.analysis.odds_math import fmt_american, fmt_point
from cfbedge.tui import fmt

COLUMNS = [
    ("h2h", "away", "Away ML"),
    ("h2h", "home", "Home ML"),
    ("spreads", "away", "Away spread"),
    ("spreads", "home", "Home spread"),
    ("totals", "over", "Over"),
    ("totals", "under", "Under"),
]

PROFILE = [
    ("ppg", "Points per game", "{:.1f}"),
    ("papg", "Points allowed per game", "{:.1f}"),
    ("margin", "Average margin", "{:+.1f}"),
    ("sp", "SP+ rating", "{:.1f}"),
    ("sp_off", "SP+ offense", "{:.1f}"),
    ("sp_def", "SP+ defense", "{:.1f}"),
    ("fpi", "FPI", "{:.1f}"),
    ("elo", "Elo", "{:.0f}"),
    ("talent", "Talent composite", "{:.0f}"),
    ("off_epa", "Offense EPA/play", "{:.3f}"),
    ("def_epa", "Defense EPA/play allowed", "{:.3f}"),
    ("off_success", "Offense success rate", "{:.3f}"),
    ("def_success", "Defense success rate allowed", "{:.3f}"),
    ("off_explosive", "Offense explosiveness", "{:.3f}"),
    ("turnovers", "Turnovers", "{:.0f}"),
    ("takeaways", "Takeaways", "{:.0f}"),
    ("sacks", "Sacks", "{:.0f}"),
    ("sacks_allowed", "Sacks allowed", "{:.0f}"),
]


class GameScreen(Screen):
    AUTO_FOCUS = "#prices"
    BINDINGS = [
        Binding("escape,backspace", "app.pop_screen", "Back"),
        Binding("p", "props", "Player props"),
    ]

    def __init__(self, game_id: str):
        super().__init__()
        self.game_id = game_id

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="game"):
            yield Static(id="title", classes="screen-title")
            yield Static(id="info", classes="status")
            yield Static("[b]p [/]player props: every book's lines next to each player's games this season",
                         classes="muted", id="props-hint")
            yield Label("Prices by book (best in each column highlighted)", classes="section")
            yield DataTable(id="prices", cursor_type="row", zebra_stripes=True)
            yield Label("Signals", classes="section")
            yield Static(id="signals")
            yield Label("Line movement (consensus across books)", classes="section")
            with Horizontal(id="moves"):
                with Vertical(classes="move"):
                    yield Static(id="spread-move")
                    yield Sparkline([], id="spread-spark")
                with Vertical(classes="move"):
                    yield Static(id="total-move")
                    yield Sparkline([], id="total-spark")
            yield DataTable(id="book-moves", cursor_type="none", zebra_stripes=True)
            yield Label("Teams", classes="section")
            yield DataTable(id="teams", cursor_type="none", zebra_stripes=True)
            yield Static(id="players", classes="muted")
            yield Label("History", classes="section")
            yield Static(id="history")
        yield Footer()

    def on_mount(self) -> None:
        self.watch(self.app, "data_version", lambda _: self.reload(), init=False)
        self.reload()
        # Focusing the prices table scrolls it into view, which hides the title.
        self.call_after_refresh(lambda: self.query_one("#game", VerticalScroll).scroll_home(animate=False))

    def reload(self) -> None:
        app = self.app
        c = app.colors()
        with db.connect(app.db_path) as conn:
            g = queries.game(conn, self.game_id)
            if g is None:
                self.query_one("#title", Static).update("Game not found")
                return
            s = queries.summarize(conn, g, app.config)
            snaps = queries.snapshots(conn, g["id"])
            opens = queries.opening(conn, g["id"])
            season = g["season"] or 0
            profiles = {}
            for side in ("away", "home"):
                prof = queries.team_profile(conn, g[side], season)
                if not prof and season:
                    prof = queries.team_profile(conn, g[side], season - 1)
                profiles[side] = prof
            players = {side: queries.top_players(conn, g[side], season) for side in ("away", "home")}
            h2h = queries.head_to_head(conn, g["home"], g["away"])
            h2h_lines = {r["id"]: queries.consensus_line(conn, r["id"]) for r in h2h}
            records = {side: queries.team_history(conn, g[side]) for side in ("away", "home")}

        self.query_one("#title", Static).update(f"{leagues.name(g['league'])} · {fmt.matchup(g, short=False)}")
        where = ", ".join(x for x in (g["venue"], g["city"], g["state"]) if x)
        self.query_one("#info", Static).update(
            f"{fmt.kickoff(g['start_time'], with_date=True)} · {where or 'venue TBD'} · {fmt.weather_long(g)}"
            f" · {fmt.score(g)}"
        )

        # Prices grid.
        prices = self.query_one("#prices", DataTable)
        prices.clear(columns=True)
        prices.add_columns("Book", *[label.replace("Away", fmt.abbr(g, "away")).replace("Home", fmt.abbr(g, "home"))
                                     for _, _, label in COLUMNS], "Seen")
        by_book: dict[str, dict] = {}
        for q in s.quotes:
            by_book.setdefault(q.book, {})[(q.market, q.side)] = q
        best: dict[tuple, float] = {}
        for q in s.quotes:
            key = (q.market, q.side)
            # Best spread/total is judged at the consensus number only.
            if q.market == "spreads" and s.spread is not None and q.point != (s.spread if q.side == "home" else -s.spread):
                continue
            if q.market == "totals" and s.total is not None and q.point != s.total:
                continue
            best[key] = max(best.get(key, 0), q.decimal)
        for book in sorted(by_book):
            row = [Text(book, style="bold")]
            seen = ""
            for market, side, _ in COLUMNS:
                q = by_book[book].get((market, side))
                if not q:
                    row.append(Text(""))
                    continue
                seen = max(seen, q.seen)
                text = fmt_american(q.price) if market == "h2h" else f"{fmt_point(q.point, market == 'spreads')} {fmt_american(q.price)}"
                is_best = abs(best.get((market, side), 0) - q.decimal) < 1e-9
                row.append(Text(text, style=f"bold {c['success']}" if is_best else ""))
            row.append(Text(fmt.age(seen), style=c["muted"]))
            prices.add_row(*row)
        if not by_book:
            prices.add_row(Text("No odds yet. Press r to pull every book's prices.", style=c["muted"]),
                           *[""] * (len(COLUMNS) + 1))

        # Signals.
        lines = []
        for a in s.arbs:
            l1, l2 = a.legs
            lines.append(
                f"[b $success]ARB {fmt.pct(a.profit_pct, 2)}  [/]{fmt.suspect(a.profit_pct, 'arb')}{fmt.bet(g, l1.quote)}  stake ${l1.stake:,.2f}"
                f"  +  {fmt.bet(g, l2.quote)}  stake ${l2.stake:,.2f}  → pays ${a.payout:,.2f}"
                f" (profit ${a.profit:,.2f} on ${app.config.bankroll:,.0f})"
            )
        for e in s.evs[:8]:
            lines.append(
                f"[b $primary]+EV {fmt.pct(e.ev)}  [/]{fmt.suspect(e.ev, 'ev')}{fmt.bet(g, e.quote)}  fair {fmt.pct(e.fair_prob)}"
                f"  Kelly {fmt.pct(e.kelly)} (1/4 Kelly ${app.config.bankroll * e.kelly / 4:,.2f})"
                f"  [$text-muted]vs {e.books_in_consensus} {'sharp ' if e.sharp else ''}books[/]"
            )
        for m in s.middles[:6]:
            lines.append(
                f"[b $secondary]MIDDLE  [/]{fmt.bet(g, m.first)}  +  {fmt.bet(g, m.second)}"
                f"  both win if {fmt.middle_window(g, m)}  hit {m.hit_return:+.2f}u, miss {m.miss_return:+.2f}u per 1u each"
            )
        if not lines:
            lines.append("[$text-muted]No arbitrage, +EV or middles at current prices.[/]")
        self.query_one("#signals", Static).update("\n".join(lines))

        # Movement.
        spread_series = movement.consensus_series(snaps, "spreads", "home")
        total_series = movement.consensus_series(snaps, "totals", "over")
        open_spread = next((o["point"] for o in opens if o["market"] == "spreads" and o["side"] == "home"), None)
        open_total = next((o["point"] for o in opens if o["market"] == "totals" and o["side"] == "over"), None)

        def describe_move(name, series, opened, as_spread):
            if not series:
                return f"{name}: no data"
            first = opened if opened is not None else series[0][1]
            now = series[-1][1]
            show = (lambda v: fmt.spread_text(g, v)) if as_spread else (lambda v: fmt_point(v, signed=False))
            delta = now - first
            arrow = "→"
            return f"{name}: open {show(first)} {arrow} now {show(now)}  ({delta:+g})  [$text-muted]{len(series)} pulls[/]"

        self.query_one("#spread-move", Static).update(describe_move("Spread", spread_series, open_spread, True))
        self.query_one("#total-move", Static).update(describe_move("Total", total_series, open_total, False))
        # Sparklines read higher as taller; flip the spread so taller = home stronger.
        for spark_id, series, sign in (("#spread-spark", spread_series, -1), ("#total-spark", total_series, 1)):
            spark = self.query_one(spark_id, Sparkline)
            # One pull has no shape; a single value draws as a solid block.
            spark.display = len(series) >= 2
            spark.data = [sign * v for _, v in series]

        moves = self.query_one("#book-moves", DataTable)
        moves.clear(columns=True)
        moves.add_columns("Book", "Market", "Side", "Open", "Now", "Move")
        for mv in sorted(movement.movements(snaps, opens), key=lambda m: (m.market, m.book, m.side)):
            if mv.side not in ("home", "over"):
                continue
            def show(p):
                return fmt_american(p.price) if mv.market == "h2h" else f"{fmt_point(p.point, mv.market == 'spreads')} ({fmt_american(p.price)})"
            delta = (f"{mv.prob_move * 100:+.1f}% prob" if mv.market == "h2h" else f"{mv.point_move:+g}")
            style = f"bold {c['warning']}" if mv.is_big() else ""
            label = fmt.abbr(g, "home") if mv.side == "home" else "Over"
            moves.add_row(mv.book, mv.market, label, show(mv.open), show(mv.current), Text(delta, style=style))

        # Teams.
        teams = self.query_one("#teams", DataTable)
        teams.clear(columns=True)
        teams.add_columns("Stat", g["away"], g["home"])
        any_stats = False
        for key, label, pattern in PROFILE:
            a, h = profiles["away"].get(key), profiles["home"].get(key)
            if a is None and h is None:
                continue
            any_stats = True
            teams.add_row(label, pattern.format(a) if a is not None else "", pattern.format(h) if h is not None else "")
        for side in ("away", "home"):
            rec = records[side][0] if records[side] else None
            if rec and rec.season == season:
                any_stats = True
        if records["away"] or records["home"]:
            def rec_text(side):
                r = next((x for x in records[side] if x.season == season), None)
                return f"{r.wins}-{r.losses}, ATS {r.ats_w}-{r.ats_l}-{r.ats_p}" if r else ""
            teams.add_row("Record / ATS (season)", rec_text("away"), rec_text("home"))
        if not any_stats:
            hint = ("No team stats yet: press 4, then t (free, from nflverse)." if g["league"] == "nfl"
                    else "No team stats yet: add a CFBD key (5), then press 4 and t.")
            teams.add_row(Text(hint, style=c["muted"]), "", "")
        player_lines = []
        for side in ("away", "home"):
            if players[side]:
                bits = [f"{p['player']} {p['category']} {p['value']:.0f}" for p in players[side][:3]]
                player_lines.append(f"{g[side]}: " + ", ".join(bits))
        self.query_one("#players", Static).update("\n".join(player_lines))

        # Head to head.
        hist = []
        for r in h2h:
            line = h2h_lines.get(r["id"])
            ats = ""
            if line and line["spread"] is not None:
                margin = r["home_points"] - r["away_points"]
                cover = margin + line["spread"]
                ats = f"  line {r['home']} {fmt_point(line['spread'])}, " + (
                    f"{r['home']} covered" if cover > 0 else f"{r['away']} covered" if cover < 0 else "push")
            hist.append(f"{r['season']}: {r['away']} {r['away_points']} @ {r['home']} {r['home_points']}{ats}")
        self.query_one("#history", Static).update(
            "\n".join(hist) or "[$text-muted]No past meetings stored. Backfill seasons from the Data screen (4, h).[/]"
        )

    def action_props(self) -> None:
        from cfbedge.tui.screens.props import PropsScreen

        self.app.push_screen(PropsScreen(self.game_id))
