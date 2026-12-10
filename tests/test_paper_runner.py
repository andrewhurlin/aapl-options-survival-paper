from datetime import date, timedelta

import pandas as pd

from options_paper import OptionQuote, OptionsPaperAccount
from paper_runner import run_paper_signal


def make_prices(n=210):
    close = [100.0 + i * 0.5 for i in range(n)]
    close[-2] = close[-3] - 2.0
    close[-1] = close[-2] - 2.0

    return pd.DataFrame({
        "high": [x + 1 for x in close],
        "low": [x - 1 for x in close],
        "close": close,
    })


def make_quote(today):
    return OptionQuote(
        symbol="AAPL_TEST_CALL",
        right="call",
        expiration=today + timedelta(days=20),
        strike=250.0,
        bid=2.00,
        ask=2.10,
        delta=0.40,
        volume=100,
        open_interest=500,
    )


def make_put_quote(today):
    return OptionQuote(
        symbol="AAPL_TEST_PUT",
        right="put",
        expiration=today + timedelta(days=20),
        strike=250.0,
        bid=2.00,
        ask=2.10,
        delta=-0.40,
        volume=100,
        open_interest=500,
    )


def test_signal_creates_paper_call():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount(starting_cash=1000)
    quote = make_quote(today)

    result = run_paper_signal(
        make_prices(),
        [quote],
        account,
        today,
    )

    assert result["action"] == "PAPER_BUY"
    assert result["right"] == "call"
    assert len(account.positions) == 1
    assert account.cash < 1000


def test_bearish_signal_creates_paper_put(monkeypatch):
    today = date(2026, 12, 7)
    account = OptionsPaperAccount(starting_cash=1000)
    quote = make_put_quote(today)

    monkeypatch.setattr(
        "paper_runner.evaluate_signal",
        lambda prices: {
            "signal": "PUT_CANDIDATE",
            "reason": "Test bearish signal",
        },
    )

    result = run_paper_signal(
        make_prices(),
        [quote],
        account,
        today,
    )

    assert result["action"] == "PAPER_BUY"
    assert result["right"] == "put"
    assert result["contract"] == "AAPL_TEST_PUT"
    assert len(account.positions) == 1
    assert account.cash < 1000


def test_trade_quantity_is_sized_within_budget():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount(starting_cash=1000)
    quote = make_quote(today)

    result = run_paper_signal(
        make_prices(),
        [quote],
        account,
        today,
        max_trade_budget=1000,
    )

    assert result["action"] == "PAPER_BUY"
    assert result["quantity"] == 4
    assert account.positions[0].quantity == 4
    assert account.positions[0].entry_cost <= 1000


def test_trade_is_skipped_when_one_contract_exceeds_budget():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount(starting_cash=1000)

    result = run_paper_signal(
        make_prices(),
        [make_quote(today)],
        account,
        today,
        max_trade_budget=100,
    )

    assert result["action"] == "NO_TRADE"
    assert result["reason"] == "Selected contract exceeds the available trade budget"
    assert account.positions == []


def test_no_signal_means_no_trade():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount()

    prices = make_prices()
    prices["close"] = [100.0 + i * 0.5 for i in range(len(prices))]
    prices["high"] = prices["close"] + 1
    prices["low"] = prices["close"] - 1

    result = run_paper_signal(prices, [], account, today)

    assert result["action"] == "NO_TRADE"
    assert len(account.positions) == 0


def test_existing_position_blocks_new_entry():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount()
    quote = make_quote(today)
    account.buy_to_open(quote)

    result = run_paper_signal(
        make_prices(),
        [quote],
        account,
        today,
    )

    assert result["action"] == "NO_TRADE"
    assert len(account.positions) == 1


def test_missing_contract_means_no_trade():
    today = date(2026, 12, 7)
    account = OptionsPaperAccount()

    result = run_paper_signal(make_prices(), [], account, today)

    assert result["action"] == "NO_TRADE"
    assert len(account.positions) == 0
