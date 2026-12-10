"""Penny-priced midpoint and quote-bounded limit-order adjustments."""

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP


CENT = Decimal("0.01")


def _decimal(value, name):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not number.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return number


def midpoint_limit_price(bid, ask, side):
    bid = _decimal(bid, "bid")
    ask = _decimal(ask, "ask")
    if bid < 0 or ask <= 0 or ask < bid:
        raise ValueError("quote must have 0 <= bid <= positive ask")
    if side not in {"buy", "sell"}:
        raise ValueError("side must be 'buy' or 'sell'")

    midpoint = ((bid + ask) / 2).quantize(CENT, rounding=ROUND_HALF_UP)
    if side == "buy":
        touch = ask.quantize(CENT, rounding=ROUND_FLOOR)
        price = min(midpoint, touch)
    else:
        touch = bid.quantize(CENT, rounding=ROUND_CEILING)
        price = max(midpoint, touch)
    if price <= 0:
        raise ValueError("quote does not allow a positive penny-priced limit")
    return float(price)


def next_working_limit_price(current_price, bid, ask, side):
    current = _decimal(current_price, "current_price").quantize(
        CENT,
        rounding=ROUND_HALF_UP,
    )
    bid = _decimal(bid, "bid")
    ask = _decimal(ask, "ask")
    if bid < 0 or ask <= 0 or ask < bid:
        raise ValueError("quote must have 0 <= bid <= positive ask")
    if side not in {"buy", "sell"}:
        raise ValueError("side must be 'buy' or 'sell'")

    if side == "buy":
        touch = ask.quantize(CENT, rounding=ROUND_FLOOR)
        if current >= touch:
            return None
        return float(min(current + CENT, touch))

    touch = bid.quantize(CENT, rounding=ROUND_CEILING)
    if current <= touch:
        return None
    return float(max(current - CENT, touch))
