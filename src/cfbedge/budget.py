"""Spread The Odds API's monthly credits over the hours that matter.

Each league is planned on its own share of the credits (the app splits the
usable credits between leagues that have games coming up), with its own
game-day rhythm: Saturdays for college, Sundays plus Monday and Thursday
nights for the NFL.


Every hour left in the month gets a weight: the six hours before a known
kickoff count most, Saturdays and Friday nights next, weekday daytime a
little (lines open and move early in the week), and nights nothing. The
usable credits (remaining minus a manual reserve) buy a fixed number of
pulls; the next pull is due once enough weight has passed since the last one
to keep that pace through the end of the month.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

MIN_INTERVAL = timedelta(minutes=30)
PRE_KICK = timedelta(hours=6)


@dataclass
class Plan:
    usable: int
    pulls_left: int
    next_at: datetime | None  # None: no automatic pull is planned
    reason: str


def month_end(now: datetime) -> datetime:
    last = calendar.monthrange(now.year, now.month)[1]
    return now.replace(day=last, hour=23, minute=59, second=59, microsecond=0)


def hour_weight(t: datetime, kickoffs: list[datetime], league: str = "ncaaf") -> float:
    """t is UTC; the weekday and hour rules read US Eastern, roughly UTC-5."""
    for k in kickoffs:
        if k - PRE_KICK <= t <= k + timedelta(hours=3):
            return 4.0
    local = t - timedelta(hours=5)
    weekday, hour = local.weekday(), local.hour
    if hour < 8:
        return 0.0
    if league == "nfl":
        if weekday == 6:  # Sunday
            return 1.5
        if weekday in (0, 3) and hour >= 15:  # Monday and Thursday nights
            return 1.0
        if weekday == 5 and hour >= 12:  # Saturday: late-season games, injury news
            return 0.5
        return 0.25
    if weekday == 5:  # Saturday
        return 1.5
    if weekday == 4 and hour >= 15:  # Friday afternoon and night
        return 1.0
    if weekday == 6 and hour >= 14:  # Sunday: next week's openers
        return 0.75
    return 0.25


def plan(
    now: datetime,
    remaining: int | None,
    reserve: int,
    cost: int,
    kickoffs: list[datetime],
    last_pull: datetime | None,
    league: str = "ncaaf",
) -> Plan:
    now = now.astimezone(timezone.utc)
    if remaining is None:
        return Plan(0, 0, None, "credit count unknown; refresh once manually")
    usable = max(0, remaining - reserve)
    pulls = usable // max(1, cost)
    if pulls <= 0:
        return Plan(usable, 0, None, f"holding {reserve} credits in reserve for manual refreshes")
    upcoming = [k.astimezone(timezone.utc) for k in kickoffs if k.astimezone(timezone.utc) > now - timedelta(hours=3)]
    if not upcoming:
        return Plan(usable, pulls, None, "no upcoming games on the slate")

    end = month_end(now).astimezone(timezone.utc)
    hours = []
    t = now.replace(minute=0, second=0, microsecond=0)
    while t <= end:
        hours.append((t, hour_weight(t, upcoming, league)))
        t += timedelta(hours=1)
    total = sum(w for _, w in hours)
    if total <= 0:
        return Plan(usable, pulls, None, "no game-relevant hours left this month")
    per_pull = total / pulls

    # Count weight from the last pull (or now) until a pull's worth has passed.
    start = last_pull.astimezone(timezone.utc) if last_pull else None
    if start is None:
        return Plan(usable, pulls, now, f"{pulls} pulls left this month")
    acc = 0.0
    t = start.replace(minute=0, second=0, microsecond=0)
    while t <= end:
        acc += hour_weight(t, upcoming, league)
        if acc >= per_pull:
            due = max(t + timedelta(hours=1), start + MIN_INTERVAL)
            return Plan(usable, pulls, max(due, now), f"{pulls} pulls left this month")
        t += timedelta(hours=1)
    return Plan(usable, pulls, None, "budget spent for the rest of the month")
