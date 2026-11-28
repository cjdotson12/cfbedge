"""Text formatting shared by the screens."""

from __future__ import annotations

from datetime import datetime, timezone

from cfbedge.analysis.odds_math import fmt_american, fmt_point
from cfbedge.sources.http import parse_time
from cfbedge.sources.weather import describe


def kickoff(start: str | None, with_date: bool = False) -> str:
    t = parse_time(start)
    if not t:
        return "TBD"
    local = t.astimezone()
    if with_date:
        return local.strftime("%a %b %-d, %-I:%M %p")
    return local.strftime("%a %-I:%M %p")


def date_range(start: str | None, end: str | None) -> str:
    a, b = parse_time(start), parse_time(end)
    if not a or not b:
        return ""
    a, b = a.astimezone(), b.astimezone()
    return f"{a:%b %-d} – {b:%b %-d}"


def abbr(game, side: str) -> str:
    return game[f"{side}_abbr"] or game[side] or "?"


def team(game, side: str, short: bool = True) -> str:
    """College teams by school; NFL teams by nickname in tight spaces."""
    if short and game["league"] == "nfl" and game[f"{side}_mascot"]:
        return game[f"{side}_mascot"]
    return game[side] or "?"


def matchup(game, short: bool = True) -> str:
    sep = "vs" if game["neutral"] else "@"
    return f"{team(game, 'away', short)} {sep} {team(game, 'home', short)}"


def spread_text(game, home_spread: float | None) -> str:
    if home_spread is None:
        return ""
    if home_spread == 0:
        return "PK"
    if home_spread < 0:
        return f"{abbr(game, 'home')} {fmt_point(home_spread)}"
    return f"{abbr(game, 'away')} {fmt_point(-home_spread)}"


def side_label(game, market: str, side: str, point: float | None) -> str:
    if market == "totals":
        return f"{'Over' if side == 'over' else 'Under'} {fmt_point(point, signed=False)}"
    team = abbr(game, side)
    if market == "h2h":
        return f"{team} ML"
    return f"{team} {fmt_point(point)}"


def bet(game, quote) -> str:
    return f"{side_label(game, quote.market, quote.side, quote.point)} {fmt_american(quote.price)} @ {quote.book}"


def weather_short(game) -> str:
    if game["indoor"]:
        return "Dome"
    if game["temp_f"] is None:
        return ""
    parts = [f"{game['temp_f']:.0f}°"]
    if (game["wind_mph"] or 0) >= 12:
        parts.append(f"{game['wind_mph']:.0f}mph")
    if (game["precip_prob"] or 0) >= 40 or (game["precip_in"] or 0) >= 0.05:
        parts.append("wet")
    return " ".join(parts)


def weather_long(game) -> str:
    if game["indoor"]:
        return "Indoors"
    if game["temp_f"] is None:
        return "No forecast yet"
    text = describe(game["wx_code"])
    parts = [p for p in [text, f"{game['temp_f']:.0f}°F"] if p]
    if game["wind_mph"] is not None:
        gust = f" (gusts {game['gust_mph']:.0f})" if game["gust_mph"] else ""
        parts.append(f"wind {game['wind_mph']:.0f} mph{gust}")
    if game["precip_prob"] is not None:
        parts.append(f"{game['precip_prob']:.0f}% precip")
    return ", ".join(parts)


def age(seen: str | None) -> str:
    t = parse_time(seen)
    if not t:
        return ""
    minutes = (datetime.now(timezone.utc) - t).total_seconds() / 60
    if minutes < 1:
        return "now"
    if minutes < 60:
        return f"{minutes:.0f}m"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f}h"
    return f"{minutes / 1440:.0f}d"


def ago(seen: str | None) -> str:
    text = age(seen)
    return "never" if not text else "just now" if text == "now" else f"{text} ago"


# Edges this large are almost always a stale price, a mismatched line or a
# book's error that will be voided, so they're flagged for a manual check.
SUSPECT = {"arb": 0.10, "ev": 0.25}


def suspect(edge: float, kind: str) -> str:
    return "[b $warning]verify: unusually large  [/]" if edge > SUSPECT[kind] else ""


def middle_window(game, m) -> str:
    """Where both legs of a middle win, in words."""
    lo, hi = min(m.hits), max(m.hits)
    span = str(lo) if lo == hi else f"{lo}-{hi}"
    if m.market == "totals":
        return f"total lands {span}"
    if lo > 0:
        return f"{abbr(game, 'home')} wins by {span}"
    if hi < 0:
        a, b = -hi, -lo
        return f"{abbr(game, 'away')} wins by {a if a == b else f'{a}-{b}'}"
    return f"margin {span} (home minus away)"


def age_minutes(seen: str | None) -> float | None:
    t = parse_time(seen)
    return (datetime.now(timezone.utc) - t).total_seconds() / 60 if t else None


def score(game) -> str:
    if game["home_points"] is None:
        return game["status"] or ""
    status = "Final" if game["completed"] else (game["status"] or "Live")
    return f"{game['away_points']}-{game['home_points']} {status}"


def pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"
