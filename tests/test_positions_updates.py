
from datetime import date, timedelta

import pytest

from options_paper import OptionQuote, OptionsPaperAccount


def make_quote(bid=2.00, ask=2.10):
    return OptionQuote(
        symbol="AAPL_TEST",
        right="call",
        expiration=date.today() + timedelta(days=20),
        strike=250,
        bid=bid,
        ask=ask,
        delta=0.40,
        volume=100,
        open_interest=500,
    )


def test_update_quote_changes_position_and_pnl():
    account = OptionsPaperAccount(starting_cash=1000)
    account.buy_to_open(make_quote())

    updated_quote = make_quote(bid=2.50, ask=2.60)
    result = account.update_quote("AAPL_TEST", updated_quote)

    assert result == 1
    assert account.positions[0].contract.bid == 2.50
    assert account.unrealized_pnl() == pytest.approx(36.70)


def test_update_quote_does_not_change_contract_identity():
    account = OptionsPaperAccount(starting_cash=1000)
    account.buy_to_open(make_quote())

    wrong_contract = OptionQuote(
        symbol="AAPL_TEST",
        right="put",
        expiration=date.today() + timedelta(days=20),
        strike=250,
        bid=2.50,
        ask=2.60,
    )

    with pytest.raises(ValueError):
        account.update_quote("AAPL_TEST", wrong_contract)
