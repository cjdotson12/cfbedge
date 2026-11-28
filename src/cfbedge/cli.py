"""Command line: `cfbedge` opens the app; subcommands run headless.

Every headless command takes --json, prints errors to stderr, and exits 0 on
success or 1 on failure, so scripts and agents can drive cfbedge.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from cfbedge import __version__, db, leagues, queries, sync
from cfbedge.analysis.odds_math import fmt_american
from cfbedge.config import Config


def _years(text: str) -> list[int]:
    if "-" in text:
        a, b = (int(x) for x in text.split("-", 1))
        return list(range(min(a, b), max(a, b) + 1))
    return [int(text)]


def _print_results(results: list[sync.Result], as_json: bool) -> int:
    ok = all(r.ok for r in results)
    if as_json:
        print(json.dumps([{"source": r.source, "ok": r.ok, "message": r.message, **r.details} for r in results]))
    for r in results:
        if not r.ok:
            print(f"{r.source}: {r.message}", file=sys.stderr)
        elif not as_json:
            print(f"{r.source}: {r.message}")
    return 0 if ok else 1


def cmd_sync(args, config: Config) -> int:
    path = db.init()
    results: list[sync.Result] = []
    what = args.what
    chosen = [args.league] if args.league else leagues.ORDER
    for league in chosen:
        if what in ("schedule", "all"):
            results.append(sync.sync_schedule(path, args.season, args.week, args.season_type, league=league))
        if what in ("odds", "all"):
            if config.odds_api_key:
                results.append(sync.sync_odds(config, path, league=league))
            elif what == "odds":
                results.append(sync.Result("oddsapi", False, "The Odds API key isn't set (cfbedge config --odds-key)"))
                break
    if what in ("weather", "all"):
        results.append(sync.sync_weather(path))
    if what in ("stats", "all") and "nfl" in chosen:
        results.append(sync.sync_nfl_history(path, [args.season or queries_current_season(path, "nfl")]))
    if what in ("stats", "all") and "ncaaf" in chosen:
        if config.cfbd_api_key:
            season = args.season or queries_current_season(path)
            results.append(sync.sync_reference(config, season, path))
            results.append(sync.sync_season(config, season, path, force=True))
        elif what == "stats" and args.league == "ncaaf":
            results.append(sync.Result("cfbd", False, "The CFBD key isn't set (cfbedge config --cfbd-key)"))
    if what == "history":
        if not args.seasons:
            print("history needs --seasons, e.g. --seasons 2014-2025", file=sys.stderr)
            return 1
        if args.league == "nfl":
            results.append(sync.sync_nfl_history(path, _years(args.seasons)))
        elif not config.cfbd_api_key:
            results.append(sync.Result("cfbd", False, "The CFBD key isn't set (cfbedge config --cfbd-key)"))
        else:
            years = _years(args.seasons)
            results.append(sync.sync_reference(config, max(years), path))
            parts = sync.SEASON_PARTS
            for y in years:
                r = sync.sync_season(config, y, path, parts=parts)
                results.append(r)
                # A part CFBD timed out on once is left out for the remaining seasons.
                parts = tuple(p for p in parts if p not in r.details.get("skipped", []))
                if not r.ok:
                    break
                if args.weather:
                    results.append(sync.sync_weather(path, season=y, league="ncaaf"))
    return _print_results(results, args.json)


def queries_current_season(path, league: str = "ncaaf") -> int:
    with db.connect(path) as conn:
        return int(sync.get_meta(conn, sync.season_key(league)) or datetime.now().year)


def _quote(q) -> dict:
    return {"book": q.book, "market": q.market, "side": q.side, "point": q.point, "price": q.price, "seen": q.seen}


def cmd_signals(args, config: Config) -> int:
    path = db.init()
    if args.bankroll:
        config.bankroll = args.bankroll
    with db.connect(path) as conn:
        summaries = queries.summaries(conn, queries.upcoming_games(conn, days=args.days, league=args.league), config)
    out = []
    for s in summaries:
        g = s.game
        game = {"id": g["id"], "league": g["league"], "away": g["away"], "home": g["home"],
                "start": g["start_time"]}
        if args.kind == "arbs":
            for a in s.arbs:
                out.append({**game, "market": a.market, "line": a.line, "profit_pct": round(a.profit_pct, 5),
                            "payout": round(a.payout, 2),
                            "legs": [{**_quote(l.quote), "stake": round(l.stake, 2)} for l in a.legs]})
        elif args.kind == "ev":
            for e in s.evs:
                out.append({**game, **_quote(e.quote), "ev": round(e.ev, 5), "fair_prob": round(e.fair_prob, 5),
                            "kelly": round(e.kelly, 5), "books_in_consensus": e.books_in_consensus,
                            "sharp": e.sharp})
        else:
            for m in s.middles:
                out.append({**game, "market": m.market, "low": m.low, "high": m.high, "hits": m.hits,
                            "hit_return": round(m.hit_return, 4), "miss_return": round(m.miss_return, 4),
                            "legs": [_quote(m.first), _quote(m.second)]})
    if args.json:
        print(json.dumps(out, indent=2))
        return 0
    if not out:
        print(f"No {args.kind} on the upcoming slate.")
        return 0
    for o in out:
        head = f"[{leagues.name(o['league'])}] {o['away']} @ {o['home']}"
        if args.kind == "arbs":
            legs = "  +  ".join(f"{l['side']} {l['point'] or ''} {fmt_american(l['price'])} @ {l['book']} ${l['stake']}"
                                for l in o["legs"])
            print(f"{o['profit_pct'] * 100:5.2f}%  {head}  {o['market']}: {legs}")
        elif args.kind == "ev":
            print(f"{o['ev'] * 100:5.2f}%  {head}  {o['market']} {o['side']} {o['point'] or ''} "
                  f"{fmt_american(o['price'])} @ {o['book']} (fair {o['fair_prob'] * 100:.1f}%)")
        else:
            legs = "  +  ".join(f"{l['side']} {l['point']} {fmt_american(l['price'])} @ {l['book']}" for l in o["legs"])
            print(f"{len(o['hits'])} pt  {head}  {o['market']}: {legs}")
    return 0


def _find_game(conn, text: str):
    """A game by id, or the next upcoming game of a team ("Rams", "Ohio State")."""
    g = queries.game(conn, text)
    if g:
        return g
    needle = text.lower()
    for row in queries.upcoming_games(conn, days=14):
        names = [row["home"], row["away"], row["home_mascot"] or "", row["away_mascot"] or ""]
        if any(needle in n.lower() for n in names if n):
            return row
    return None


def cmd_props(args, config: Config) -> int:
    from cfbedge.analysis import props

    path = db.init()
    with db.connect(path) as conn:
        g = _find_game(conn, args.game)
    if g is None:
        print(f"No game found for {args.game!r} (use a game id or a team in the next two weeks)", file=sys.stderr)
        return 1
    results = [sync.sync_espn_props(path, g["id"]), sync.sync_player_logs(config, path, g["id"])]
    if args.pull:
        if not config.odds_api_key:
            print("The Odds API key isn't set (cfbedge config --odds-key)", file=sys.stderr)
            return 1
        results.append(sync.sync_props(config, path, g["id"]))
    failed = [r for r in results if not r.ok]
    for r in failed:
        print(f"{r.source}: {r.message}", file=sys.stderr)
    with db.connect(path) as conn:
        quotes = queries.prop_quotes(conn, g["id"])
        logs = queries.player_logs(conn, g, [q.player for q in quotes])
    out = []
    for line in props.summarize(quotes, config.ev_threshold, sharp_books=set(config.sharp_books)):
        key = props.match_player(line.player, logs)
        rec = props.record(logs[key], line.stat, line.point) if key and line.stat else None
        q = lambda x: {"book": x.book, "price": x.price} if x else None  # noqa: E731
        out.append({
            "player": line.player, "team": line.team or (logs[key][0]["team"] if key else None),
            "market": line.market, "line": line.point, "open": line.open_point, "books": line.books,
            "best_over": q(line.over), "best_under": q(line.under),
            "arb_pct": line.arb_pct, "fair_over": line.fair_over, "ev": line.ev,
            "ev_side": line.ev_quote.side if line.ev_quote else None,
            "games": [{"value": x.value, "opponent": x.opponent} for x in rec.games] if rec else [],
            "hits": rec.hits if rec else None,
        })
    if args.json:
        print(json.dumps({"game": {"id": g["id"], "away": g["away"], "home": g["home"], "start": g["start_time"]},
                          "props": out}, indent=2))
        return 1 if failed and not out else 0
    print(f"{g['away']} @ {g['home']}  ({len(out)} props)")
    for o in out:
        over = f"O {fmt_american(o['best_over']['price'])} {o['best_over']['book']}" if o["best_over"] else ""
        under = f"U {fmt_american(o['best_under']['price'])} {o['best_under']['book']}" if o["best_under"] else ""
        hits = f"{o['hits']}/{len(o['games'])}" if o["games"] else "-"
        vals = " ".join(f"{x['value']:g}" for x in o["games"][:10])
        label = props.MARKETS.get(o["market"], (o["market"],))[0]
        print(f"{o['player']:<24} {label:<11} {o['line']:>6g}  {over:<22} {under:<22} {hits:>6}  {vals}")
    if not out and not args.pull:
        print("No props stored. Add --pull to fetch every book's props "
              f"(up to {config.props_cost} credits).")
    return 1 if failed and not out else 0


def cmd_status(args, config: Config) -> int:
    path = db.init()
    with db.connect(path) as conn:
        info = {
            "database": str(path),
            "odds_api_key": bool(config.odds_api_key),
            "cfbd_api_key": bool(config.cfbd_api_key),
            "odds_api_credits_remaining": sync.get_meta(conn, "oddsapi_remaining"),
            "cfbd_calls_this_month": sync.cfbd_calls_this_month(conn),
            "games": conn.execute("SELECT COUNT(*) FROM games").fetchone()[0],
            "price_changes": conn.execute("SELECT COUNT(*) FROM odds_snapshots").fetchone()[0],
            "historical_lines": conn.execute("SELECT COUNT(*) FROM historical_lines").fetchone()[0],
            "last_sync": {r["source"]: r["last_at"] for r in conn.execute("SELECT * FROM sync_log")},
        }
    if args.json:
        print(json.dumps(info, indent=2))
    else:
        for k, v in info.items():
            print(f"{k}: {v}")
    return 0


def cmd_config(args, config: Config) -> int:
    changed = False
    for attr, value in (("odds_api_key", args.odds_key), ("cfbd_api_key", args.cfbd_key)):
        if value is not None:
            # "-" reads the key from stdin so it stays out of shell history.
            setattr(config, attr, sys.stdin.readline().strip() if value == "-" else value.strip())
            changed = True
    if args.bankroll is not None:
        config.bankroll = args.bankroll
        changed = True
    if changed:
        config.save()
        print(f"Saved {config.path}")
    else:
        print(f"{config.path}\nodds_api_key: {'set' if config.odds_api_key else 'missing'}\n"
              f"cfbd_api_key: {'set' if config.cfbd_api_key else 'missing'}\nbankroll: {config.bankroll:g}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cfbedge", description="College football and NFL odds, arbitrage and analytics.")
    parser.add_argument("--version", action="version", version=f"cfbedge {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("open", help="open the app (the default)")

    p = sub.add_parser("sync", help="pull data from the sources")
    p.add_argument("what", choices=["schedule", "odds", "weather", "stats", "history", "all"])
    p.add_argument("--season", type=int)
    p.add_argument("--week", type=int)
    p.add_argument("--season-type", choices=["regular", "postseason"])
    p.add_argument("--seasons", help="history: a year or range, e.g. 2014-2025")
    p.add_argument("--weather", action="store_true", help="history: also backfill game weather (CFB)")
    p.add_argument("--league", choices=leagues.ORDER, help="one league (default: both; history: ncaaf)")
    p.add_argument("--json", action="store_true")

    for kind, text in (("arbs", "arbitrage"), ("ev", "+EV lines"), ("middles", "middles")):
        p = sub.add_parser(kind, help=f"list {text} on the upcoming slate from stored odds")
        p.add_argument("--days", type=int, default=8)
        p.add_argument("--bankroll", type=float)
        p.add_argument("--league", choices=leagues.ORDER, help="one league (default: both)")
        p.add_argument("--json", action="store_true")
        p.set_defaults(kind=kind)

    p = sub.add_parser("props", help="a game's player props next to each player's games this season")
    p.add_argument("game", help="game id, or a team playing in the next two weeks")
    p.add_argument("--pull", action="store_true", help="fetch every book's props first (costs credits)")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("status", help="keys, credits and what's stored")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("config", help="set keys and bankroll (use - to read a key from stdin)")
    p.add_argument("--odds-key")
    p.add_argument("--cfbd-key")
    p.add_argument("--bankroll", type=float)

    args = parser.parse_args(argv)
    config = Config.load()
    if args.command in (None, "open"):
        from cfbedge.tui.app import run

        return run()
    if args.command == "sync":
        return cmd_sync(args, config)
    if args.command in ("arbs", "ev", "middles"):
        return cmd_signals(args, config)
    if args.command == "props":
        return cmd_props(args, config)
    if args.command == "status":
        return cmd_status(args, config)
    if args.command == "config":
        return cmd_config(args, config)
    parser.print_help()
    return 1
