from datetime import date, timedelta
import pytest
from options_paper import OptionQuote, OptionsPaperAccount
from survival_overlay import assess_survival

def quote(bid=1.00, ask=1.10):
    return OptionQuote("AAPL", "call", date.today()+timedelta(days=21), 200,
                       bid, ask, 0.40, 100, 500)

def test_buy_and_close_calculates_pnl():
    acct = OptionsPaperAccount(1000, fee_per_contract=0, slippage=0)
    acct.buy_to_open(quote(), 1)
    result = acct.sell_to_close()
    assert result["pnl"] == pytest.approx(0.0)

def test_rejects_oversized_position():
    acct = OptionsPaperAccount(50, fee_per_contract=0, slippage=0)
    with pytest.raises(ValueError):
        acct.buy_to_open(quote(), 1)


def test_quantity_sizing_reserves_ask_even_with_midpoint_simulated_fills():
    acct = OptionsPaperAccount(1000, fee_per_contract=0, slippage=0)
    assert acct.max_affordable_quantity(quote(bid=2.0, ask=2.1), 415) == 1


def test_contract_filter_selects_eligible_call():
    acct = OptionsPaperAccount()
    q = quote()
    selected = acct.choose_contract([q], "call", date.today())
    assert selected is q

def test_wrong_right_not_selected():
    acct = OptionsPaperAccount()
    assert acct.choose_contract([quote()], "put", date.today()) is None

def test_invalid_right_rejected():
    with pytest.raises(ValueError):
        OptionsPaperAccount().choose_contract([], "stock", date.today())

def test_survival_overlay_reduces_risk_when_runway_is_short():
    stable = assess_survival(1000, 10000)
    stressed = assess_survival(1000, 2000)
    assert stressed.max_position_risk < stable.max_position_risk
