
from datetime import date, timedelta

import pytest

from options_paper import OptionQuote, OptionsPaperAccount
from paper_state import save_account, load_account


def test_account_survives_restart(tmp_path):
    filename = tmp_path / "paper_account.json"

    account = OptionsPaperAccount(starting_cash=1000)
    quote = OptionQuote(
        symbol="AAPL_TEST",
        right="call",
        expiration=date.today() + timedelta(days=20),
        strike=250,
        bid=2.00,
        ask=2.10,
        delta=0.40,
        volume=100,
        open_interest=500,
    )

    account.buy_to_open(quote)
    save_account(account, filename)

    restored = load_account(filename)

    assert restored.cash == account.cash
    assert len(restored.positions) == 1
    assert restored.positions[0].contract.symbol == "AAPL_TEST"
    assert restored.positions[0].entry_price == pytest.approx(2.06)


def test_missing_file_creates_new_account(tmp_path):
    filename = tmp_path / "missing.json"

    account = load_account(filename)

    assert account.cash == 1000
    assert account.positions == []
