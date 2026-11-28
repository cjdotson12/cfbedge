import pytest

from cfbedge.analysis.arbitrage import find_arbs, stakes
from cfbedge.analysis.ev import find_ev, kelly
from cfbedge.analysis.middles import find_middles
from cfbedge.analysis.movement import consensus_series, movements
from cfbedge.analysis.odds_math import Quote


def q(book, market, side, price, point=None):
    return Quote(book, market, side, point, price, "2026-11-26T12:00:00+00:00")


def test_moneyline_arb_and_stakes():
    quotes = [q("a", "h2h", "home", +150), q("a", "h2h", "away", -200),
              q("b", "h2h", "home", -190), q("b", "h2h", "away", +210)]
    arbs = find_arbs("g", quotes, bankroll=1000)
    assert len(arbs) == 1
    arb = arbs[0]
    # 1/2.5 + 1/3.1 = 0.7226 -> 38.4% guaranteed.
    assert arb.margin == pytest.approx(1 / 2.5 + 1 / 3.1)
    assert arb.profit_pct == pytest.approx(1 / arb.margin - 1)
    home, away = sorted(arb.legs, key=lambda l: l.quote.side)[::-1]
    # Both outcomes pay the same.
    assert home.stake * 2.5 == pytest.approx(away.stake * 3.1)
    assert home.stake + away.stake == pytest.approx(1000)


def test_no_arb_on_normal_market():
    quotes = [q("a", "h2h", "home", -110), q("a", "h2h", "away", -110),
              q("b", "h2h", "home", -105), q("b", "h2h", "away", -115)]
    assert find_arbs("g", quotes) == []


def test_spread_arb_needs_matching_points():
    # Home -3 +105 at A and away +3 +105 at B is an arb; away +3.5 is not the same line.
    quotes = [q("a", "spreads", "home", +105, -3), q("b", "spreads", "away", +105, 3),
              q("c", "spreads", "away", +200, 3.5)]
    arbs = find_arbs("g", quotes)
    assert len(arbs) == 1 and arbs[0].line == -3


def test_stakes_equalize_payout():
    s, payout = stakes([2.1, 2.1], 100)
    assert s == pytest.approx([50, 50])
    assert payout == pytest.approx(105)


def test_ev_against_consensus():
    quotes = []
    for book in ("a", "b", "c"):
        quotes += [q(book, "h2h", "home", -110), q(book, "h2h", "away", -110)]
    quotes.append(q("soft", "h2h", "home", +115))
    quotes.append(q("soft", "h2h", "away", -140))
    bets = find_ev("g", quotes, threshold=0.02)
    assert len(bets) == 1
    bet = bets[0]
    assert bet.quote.book == "soft" and bet.quote.side == "home"
    assert bet.fair_prob == pytest.approx(0.5, abs=0.01)
    assert bet.ev == pytest.approx(0.5 * 2.15 - 1, abs=0.01)
    assert bet.kelly == pytest.approx(kelly(bet.fair_prob, 2.15))


def test_ev_prefers_sharp_books():
    quotes = [q("pinnacle", "h2h", "home", -150), q("pinnacle", "h2h", "away", +135)]
    for book in ("a", "b", "c"):
        quotes += [q(book, "h2h", "home", -110), q(book, "h2h", "away", -110)]
    bets = find_ev("g", quotes, threshold=0.02, sharp_books={"pinnacle"})
    # Against the sharp price, -110 on home is +EV.
    assert any(b.quote.side == "home" and b.sharp for b in bets)


def test_spread_middle():
    quotes = [q("a", "spreads", "home", -110, 7.5), q("b", "spreads", "away", -110, -6.5)]
    middles = find_middles("g", quotes)
    assert len(middles) == 1
    m = middles[0]
    # Home loses by exactly 7: home +7.5 covers and away -6.5 covers.
    assert m.hits == [-7]
    assert m.hit_return == pytest.approx(2 * (100 / 110))
    assert m.miss_return == pytest.approx(100 / 110 - 1)


def test_no_middle_when_only_a_push_is_possible():
    quotes = [q("a", "spreads", "home", -110, -7), q("b", "spreads", "away", -110, 7.5)]
    assert find_middles("g", quotes) == []


def test_totals_middle():
    quotes = [q("a", "totals", "over", -110, 50.5), q("b", "totals", "under", -110, 52.5)]
    m = find_middles("g", quotes)
    assert [x.hits for x in m] == [[51, 52]]


def test_movement_and_consensus():
    snaps = [
        {"book": "a", "market": "spreads", "side": "home", "point": -3.0, "price": -110, "fetched_at": "t1"},
        {"book": "b", "market": "spreads", "side": "home", "point": -3.5, "price": -110, "fetched_at": "t1"},
        {"book": "a", "market": "spreads", "side": "home", "point": -5.0, "price": -110, "fetched_at": "t2"},
    ]
    moves = {m.book: m for m in movements(snaps)}
    assert moves["a"].point_move == -2.0 and moves["a"].is_big()
    assert not moves["b"].is_big()
    series = consensus_series(snaps, "spreads", "home")
    assert series == [("t1", -3.25), ("t2", -4.25)]
    opened = movements(snaps, [{"book": "b", "market": "spreads", "side": "home", "point": -1.0, "price": -110}])
    assert {m.book: m for m in opened}["b"].point_move == -2.5
