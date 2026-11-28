import pytest

from cfbedge.analysis.odds_math import (
    american_to_decimal, decimal_to_american, fmt_american, fmt_point, implied, no_vig, no_vig_power, point_key,
)


def test_american_decimal_round_trip():
    assert american_to_decimal(150) == pytest.approx(2.5)
    assert american_to_decimal(-200) == pytest.approx(1.5)
    assert american_to_decimal(100) == pytest.approx(2.0)
    for a in (-500, -110, 100, 120, 450):
        assert decimal_to_american(american_to_decimal(a)) == a


def test_rejects_non_prices():
    with pytest.raises(ValueError):
        american_to_decimal(50)
    with pytest.raises(ValueError):
        decimal_to_american(1.0)


def test_implied_and_no_vig():
    assert implied(-110) == pytest.approx(0.5238, abs=1e-4)
    fair = no_vig([implied(-110), implied(-110)])
    assert fair == pytest.approx([0.5, 0.5])
    power = no_vig_power([implied(-300), implied(+250)])
    assert sum(power) == pytest.approx(1.0, abs=1e-9)
    # Power shades the longshot more than the multiplicative method does.
    mult = no_vig([implied(-300), implied(+250)])
    assert power[1] < mult[1]


def test_formatting():
    assert fmt_american(150) == "+150"
    assert fmt_american(-110) == "-110"
    assert fmt_point(3.5) == "+3.5"
    assert fmt_point(-7.0) == "-7"
    assert fmt_point(0) == "PK"
    assert fmt_point(51.5, signed=False) == "51.5"


def test_point_key_aligns_both_sides():
    assert point_key("spreads", "home", -3.5) == -3.5
    assert point_key("spreads", "away", 3.5) == -3.5
    assert point_key("totals", "over", 51.5) == 51.5
