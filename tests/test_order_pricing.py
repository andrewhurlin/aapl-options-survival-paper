import pytest

from order_pricing import midpoint_limit_price, next_working_limit_price


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_midpoint_limit_price(side):
    assert midpoint_limit_price(2.40, 2.60, side) == 2.50


def test_midpoint_rounding_stays_within_touch_quotes():
    assert midpoint_limit_price(2.40, 2.41, "buy") == 2.41
    assert midpoint_limit_price(2.40, 2.41, "sell") == 2.41


def test_buy_limit_steps_up_one_cent_and_stops_at_ask():
    assert next_working_limit_price(2.50, 2.40, 2.60, "buy") == 2.51
    assert next_working_limit_price(2.59, 2.40, 2.60, "buy") == 2.60
    assert next_working_limit_price(2.60, 2.40, 2.60, "buy") is None


def test_sell_limit_steps_down_one_cent_and_stops_at_bid():
    assert next_working_limit_price(2.50, 2.40, 2.60, "sell") == 2.49
    assert next_working_limit_price(2.41, 2.40, 2.60, "sell") == 2.40
    assert next_working_limit_price(2.40, 2.40, 2.60, "sell") is None


def test_invalid_quote_is_rejected():
    with pytest.raises(ValueError, match="quote"):
        midpoint_limit_price(2.60, 2.40, "buy")
