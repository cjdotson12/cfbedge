"""One game's player props: every book's line and price, and what each
player did in every game this season, side by side."""

from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import Screen
from textual.containers import VerticalScroll
from textual.widgets import DataTable, Footer, Static

from cfbedge import db, leagues, queries, sync
from cfbedge.analysis import props
from cfbedge.analysis.odds_math import fmt_american
from cfbedge.tui import fmt
from cfbedge.tui.modals import ConfirmScreen

GAMES_SHOWN = 12
# Books' numbers shown either side of the main line in the detail panel.
NEARBY_LINES = 2
FILTERS = [None, *props.MARKETS]


class PropsScreen(Screen):
    AUTO_FOCUS = "#props"
    BINDINGS = [
        Binding("escape,backspace", "app.pop_screen", "Back"),
        Binding("p", "pull", "Pull every book's props"),
        Binding("f", "cycle_filter", "Prop type"),
    ]

    def __init__(self, game_id: str):
        super().__init__()
        self.game_id = game_id
        self.market: str | None = None
        self.lines: list[props.PropLine] = []
        self.logs: dict[str, list[dict]] = {}
        self.notes: dict[str, str] = {}
        self.fetching = True

    def compose(self) -> ComposeResult:
        yield Static(id="title", classes="screen-title")
        yield Static(id="status", classes="status")
        yield DataTable(id="props", cursor_type="row", zebra_stripes=True)
        yield Static(id="empty", classes="empty")
        with VerticalScroll(id="prop-detail-box"):
            yield Static(id="prop-detail")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns(
            "Player", "Team", "Prop", "Line", "Best over", "Best under", "Books", "Signal", "Hit", "Avg",
            "Game by game (latest first)")
        self.watch(self.app, "data_version", lambda _: self.reload(), init=False)
        self.reload()
        self.fetch_free()

    # ------------------------------------------------------------ data

    @work(thread=True, exclusive=True, group="props-free")
    def fetch_free(self, force: bool = False) -> None:
        """The free parts: DraftKings' lines from ESPN and the season's
        player stats (nflverse; 2 CFBD calls for college, twice a day)."""
        app = self.app
        r1 = sync.sync_espn_props(app.db_path, self.game_id, force=force)
        r2 = sync.sync_player_logs(app.config, app.db_path, self.game_id, force=force)
        self.notes = {"espn": "" if r1.ok else r1.message, "players": "" if r2.ok else r2.message}
        self.fetching = False
        app.call_from_thread(self.reload)

    @work(thread=True, exclusive=True, group="props-paid")
    def pull_worker(self) -> None:
        app = self.app
        result = sync.sync_props(app.config, app.db_path, self.game_id)
        app.call_from_thread(app._finished, "Props", result, False)
        self.fetch_free()

    def reload(self) -> None:
        app = self.app
        c = app.colors()
        with db.connect(app.db_path) as conn:
            g = queries.game(conn, self.game_id)
            if g is None:
                self.query_one("#title", Static).update("Game not found")
                return
            quotes = queries.prop_quotes(conn, self.game_id)
            pulled = queries.props_pulled(conn, self.game_id)
            self.logs = queries.player_logs(conn, g, [q.player for q in quotes])
            remaining = sync.get_meta(conn, "oddsapi_remaining")
        self.game = g
        lines = props.summarize(quotes, app.config.ev_threshold, sharp_books=set(app.config.sharp_books))
        for line in lines:
            key = props.match_player(line.player, self.logs)
            if key and not line.team:
                line.team = self.logs[key][0]["team"]
        self.lines = [l for l in lines if self.market is None or l.market == self.market]

        shown = props.MARKETS[self.market][0] if self.market else "all props"
        self.query_one("#title", Static).update(
            f"Props · {leagues.name(g['league'])} · {fmt.matchup(g, short=False)}   [$text-muted]{shown}[/]")
        left = f"{remaining} credits left" if remaining is not None else "credits unknown"
        bits = [
            f"[b]p [/]pulls every book (up to {app.config.props_cost} credits, {left})",
            "every book " + (f"pulled {fmt.ago(pulled['oddsapi'])}" if "oddsapi" in pulled else "not pulled yet"),
        ]
        if g["league"] == "nfl":
            bits.append("DraftKings lines from ESPN " + (f"{fmt.ago(pulled['espn'])}" if "espn" in pulled
                                                         else "loading" if self.fetching else "none posted"))
        bits.append("[b]f [/]prop type")
        problems = [n for n in self.notes.values() if n]
        self.query_one("#status", Static).update(
            " · ".join(bits) + "".join(f"\n[$warning]{p}[/]" for p in problems))

        table = self.query_one(DataTable)
        cursor = table.cursor_row
        table.clear()
        for i, line in enumerate(self.lines):
            table.add_row(*self._row(line, c), key=str(i))
        if self.lines:
            table.move_cursor(row=min(cursor, len(self.lines) - 1))
        empty = self.query_one("#empty", Static)
        empty.display = not self.lines
        if self.fetching:
            empty.update("Loading free lines and player stats…")
        elif quotes and not self.lines:
            empty.update("No props of this type. Press f for another.")
        else:
            empty.update(
                f"No props yet. Press p to pull every book's lines for this game (up to {app.config.props_cost} "
                "credits). Books usually post props a few days before kickoff."
                + ("" if g["league"] == "nfl" else " ESPN has no free college props."))
        self.show_detail()

    # ------------------------------------------------------------ rendering

    def _record(self, line: props.PropLine) -> props.Record | None:
        key = props.match_player(line.player, self.logs)
        if key is None or line.stat is None:
            return None
        return props.record(self.logs[key], line.stat, line.point)

    def _price(self, q: props.PropQuote | None, c: dict) -> Text:
        if q is None:
            return Text("")
        return Text.assemble((fmt_american(q.price), "bold"), (f" {q.book}", c["muted"]))

    def _line_text(self, line: props.PropLine) -> Text:
        if line.market == "player_anytime_td":
            return Text("1+ TD")
        text = Text(f"{line.point:g}")
        if line.open_point is not None and line.open_point != line.point:
            text.append(f" (open {line.open_point:g})", style=self.app.colors()["muted"])
        if line.other_lines:
            text.append(f" +{line.other_lines} alt", style=self.app.colors()["muted"])
        return text

    def _row(self, line: props.PropLine, c: dict) -> list:
        signal = Text("")
        if line.arb_pct is not None:
            signal = Text(f"ARB {fmt.pct(line.arb_pct, 2)}" + (" verify" if line.arb_pct > fmt.SUSPECT["arb"] else ""),
                          style=f"bold {c['success']}")
        elif line.ev is not None and line.ev_quote is not None:
            side = {"over": "O", "under": "U"}[line.ev_quote.side]
            signal = Text(f"+EV {fmt.pct(line.ev)} {side}" + (" verify" if line.ev > fmt.SUSPECT["ev"] else ""),
                          style=c["primary"])
        rec = self._record(line)
        hit = avg = ""
        games = Text("no games this season" if rec is None or not rec.games else "", style=c["muted"])
        if rec and rec.games:
            hit = f"{rec.hits}/{len(rec.games)}"
            avg = f"{rec.average:.1f}" if line.market == "player_receptions" else f"{rec.average:.0f}"
            if line.market == "player_anytime_td":
                avg = f"{rec.average:.2f}"
            for gs in rec.games[:GAMES_SHOWN]:
                over = gs.value > line.point
                # Overs bright, unders dim: reads the same in themes whose red isn't red.
                games.append(f"{gs.value:>5.0f}", style=f"bold {c['success']}" if over else c["muted"])
        team = fmt.team(self.game, "home") if line.team == self.game["home"] else (
            fmt.team(self.game, "away") if line.team == self.game["away"] else (line.team or ""))
        return [
            Text(line.player, style="bold"), team, line.label, self._line_text(line),
            self._price(line.over, c), self._price(line.under, c),
            str(line.books or ""), signal, hit, avg, games,
        ]

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.show_detail()

    def show_detail(self) -> None:
        detail = self.query_one("#prop-detail", Static)
        table = self.query_one(DataTable)
        if not self.lines or table.cursor_row is None or table.cursor_row >= len(self.lines):
            detail.update("")
            return
        line = self.lines[table.cursor_row]
        c = self.app.colors()
        out = Text()
        out.append(f"{line.player} · {line.label}\n", style=f"bold {c['primary']}")
        # Every book at every number.
        by_point: dict[float, dict[str, dict[str, props.PropQuote]]] = {}
        for q in line.quotes:
            if q.point is None:
                continue
            by_point.setdefault(q.point, {}).setdefault(q.book, {})[q.side] = q
        points = sorted(by_point)
        main = points.index(line.point) if line.point in points else 0
        shown = points[max(0, main - NEARBY_LINES):main + NEARBY_LINES + 1]
        for point in shown:
            label = "1+ TD" if line.market == "player_anytime_td" else f"{point:g}"
            out.append(f"  {label:>7}  ", style="bold" if point == line.point else c["muted"])
            parts = []
            for book, sides in sorted(by_point[point].items()):
                o, u, espn = sides.get("over"), sides.get("under"), sides.get("line")
                opened = f" (opened {espn.open_point:g})" if espn and espn.open_point is not None else ""
                if not o and not u:
                    parts.append(f"{book} line only{opened}")
                    continue
                names = ("Yes", "No") if line.market == "player_anytime_td" else ("O", "U")
                parts.append(f"{book} {names[0]} {fmt_american(o.price) if o else '-'} / "
                             f"{names[1]} {fmt_american(u.price) if u else '-'}{opened}")
            out.append("   ".join(parts) + "\n")
        if len(shown) < len(points):
            out.append(f"  {len(points) - len(shown)} more numbers from {points[0]:g} to {points[-1]:g}\n",
                       style=c["muted"])
        if line.fair_over is not None:
            out.append(f"  Fair chance of over: {fmt.pct(line.fair_over)} (books' prices without the vig)\n",
                       style=c["muted"])
        rec = self._record(line)
        if rec and rec.games:
            out.append(f"  This season: {rec.hits} of {len(rec.games)} games over {line.point:g} "
                       "(highlighted), latest first", style="bold")
            if len(rec.games) < 5:
                out.append("  (small sample)", style=c["warning"])
            out.append("\n  ")
            for gs in rec.games:
                vs = fmt_opp(self.game, gs.opponent)
                out.append(f"{gs.value:g}", style=f"bold {c['success']}" if gs.value > line.point else "")
                out.append(f" {vs}    ", style=c["muted"])
        elif rec is None:
            out.append("  No game stats found for this player this season.", style=c["muted"])
        self._defense(line, out, c)
        detail.update(out)

    def _defense(self, line: props.PropLine, out: Text, c: dict) -> None:
        """What the other team's defense allowed in this stat, game by game."""
        g = self.game
        if line.team not in (g["home"], g["away"]) or line.stat is None:
            return
        defense = g["away"] if line.team == g["home"] else g["home"]
        key = props.match_player(line.player, self.logs)
        position = (self.logs[key][0].get("position") or None) if key else None
        with db.connect(self.app.db_path) as conn:
            games = queries.defense_log(conn, g["league"], g["season"], defense, line.stat, position)
            rank = queries.defense_rank(conn, g["league"], g["season"], defense, line.stat)
        name = fmt.team(g, "home" if defense == g["home"] else "away")
        out.append(f"\n\n  {name} defense vs {line.label.lower()}", style=f"bold {c['primary']}")
        games = [x for x in games if x["total"] is not None]
        if not games:
            out.append("  no games stored yet", style=c["muted"])
            return
        # College box scores have no positions; name the role by the stat.
        role = {"pass_yds": "passer", "rush_yds": "rusher", "rec": "receiver", "rec_yds": "receiver"}.get(
            line.stat, "player")
        who = f"a {position or role}"
        td = line.market == "player_anytime_td"
        hits = sum(1 for x in games if (x["top"] or 0) > line.point)
        avg = sum(x["total"] for x in games) / len(games)
        bits = [f"{who} {'scored' if td else f'went over {line.point:g}'} in {hits} of {len(games)} games",
                f"allows {avg:.1f} per game" if td or line.stat == "rec" else f"allows {avg:.0f} per game"]
        if rank:
            n, total = rank[0], rank[1]
            bits[-1] += f" ({ordinal(n)} most of {total})"
        out.append(": " + " · ".join(bits), style="bold")
        # Passing yards: the top passer is the team total, so show it once.
        both = line.stat != "pass_yds"
        out.append(f"\n  best {position or role}" + (" / team total" if both else "") +
                   " allowed, latest first\n  ", style=c["muted"])
        for x in games:
            top = x["top"] or 0
            out.append(f"{top:g}", style=f"bold {c['success']}" if top > line.point else "")
            extra = f"/{x['total']:g}" if both else ""
            out.append(f"{extra} {fmt_opp(g, x['offense'])}    ", style=c["muted"])

    # ------------------------------------------------------------ actions

    def action_cycle_filter(self) -> None:
        self.market = FILTERS[(FILTERS.index(self.market) + 1) % len(FILTERS)]
        self.reload()

    def action_pull(self) -> None:
        app = self.app
        if not app.config.odds_api_key:
            app.notify("Add a free Odds API key in Settings (5) to pull every book's props.", severity="warning")
            return
        with db.connect(app.db_path) as conn:
            remaining = sync.get_meta(conn, "oddsapi_remaining")
        cost = app.config.props_cost
        types = ", ".join(props.MARKETS.get(m, (m,))[0] for m in app.config.prop_markets)
        left = f"{remaining} left" if remaining is not None else "remaining count unknown"
        message = (f"Pull player props for {fmt.matchup(self.game, short=False)} from every US book?\n\n"
                   f"{types}.\nCosts up to {cost} credits, 1 per prop type books have posted ({left}).")

        def go(ok: bool | None) -> None:
            if ok:
                self.pull_worker()

        app.push_screen(ConfirmScreen("Pull props", message), go)


def fmt_opp(game, opponent: str | None) -> str:
    if not opponent:
        return ""
    words = opponent.split()
    # NFL: the nickname reads best ("Bills"); college: the school.
    return f"v {words[-1] if game['league'] == 'nfl' and len(words) > 1 else opponent}"


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
