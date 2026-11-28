from datetime import datetime, timedelta, timezone

from cfbedge.budget import hour_weight, plan

# A Wednesday afternoon (US Eastern) in a 30-day month.
NOW = datetime(2026, 11, 18, 18, 0, tzinfo=timezone.utc)
SATURDAY_NOON_ET = datetime(2026, 11, 21, 17, 0, tzinfo=timezone.utc)


def test_unknown_credits_waits_for_a_manual_pull():
    p = plan(NOW, None, 30, 3, [SATURDAY_NOON_ET], None)
    assert p.next_at is None and "unknown" in p.reason


def test_reserve_is_never_spent():
    p = plan(NOW, 32, 30, 3, [SATURDAY_NOON_ET], NOW - timedelta(hours=1))
    assert p.next_at is None and p.pulls_left == 0


def test_no_games_no_polling():
    assert plan(NOW, 400, 30, 3, [], None).next_at is None


def test_first_pull_is_now():
    p = plan(NOW, 400, 30, 3, [SATURDAY_NOON_ET], None)
    assert p.next_at == NOW and p.pulls_left == 123


def test_pace_spreads_pulls_and_respects_minimum_gap():
    last = NOW - timedelta(minutes=5)
    p = plan(NOW, 400, 30, 3, [SATURDAY_NOON_ET], last)
    assert p.next_at is not None
    assert p.next_at >= last + timedelta(minutes=30)
    # Fewer credits mean longer gaps.
    lean = plan(NOW, 60, 30, 3, [SATURDAY_NOON_ET], last)
    assert lean.next_at > p.next_at


def test_kickoff_window_weighs_most():
    assert hour_weight(SATURDAY_NOON_ET - timedelta(hours=2), [SATURDAY_NOON_ET]) == 4.0
    # 3 AM Eastern on a Tuesday counts for nothing.
    assert hour_weight(datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc), []) == 0.0
