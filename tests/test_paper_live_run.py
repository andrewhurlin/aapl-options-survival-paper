from datetime import date, timedelta

import pytest
import requests

from options_paper import OptionQuote
from paper_live_run import (
    OrderSubmissionUncertainError,
    _account_exposure_and_symbols,
    run_cycle,
    run_universe_cycle,
    submit_sandbox_equity_order,
    submit_sandbox_order,
)


class FakeBroker:
    def __init__(self):
        self.orders = []
        self.equity_orders = []
        self.account_orders = []
        self.positions = []

    def submit_option_limit_order(self, **kwargs):
        self.orders.append(kwargs)
        return {"order": {"id": 123, "status": "ok"}}

    def submit_equity_limit_order(self, **kwargs):
        self.equity_orders.append(kwargs)
        return {"order": {"id": 124, "status": "ok"}}

    def get_account_orders(self):
        return self.account_orders

    def get_account_positions(self):
        return self.positions


def test_sandbox_order_uses_selected_option_and_midpoint():
    quote = OptionQuote(
        symbol="NVDA270115C00250000",
        right="call",
        expiration=date(2027, 1, 15),
        strike=250,
        bid=2.4,
        ask=2.5,
    )
    broker = FakeBroker()

    response = submit_sandbox_order(
        {
            "action": "PAPER_BUY",
            "right": "call",
            "contract": quote.symbol,
            "quantity": 3,
        },
        [quote],
        broker,
    )

    assert response == {"order": {"id": 123, "status": "ok"}}
    assert broker.orders == [{
        "symbol": "NVDA",
        "option_symbol": quote.symbol,
        "side": "buy_to_open",
        "quantity": 3,
        "limit_price": 2.45,
        "duration": "gtc",
    }]


def test_no_trade_signal_does_not_submit_an_order():
    broker = FakeBroker()

    response = submit_sandbox_order(
        {"action": "NO_TRADE"},
        [],
        broker,
    )

    assert response is None
    assert broker.orders == []


def test_sandbox_equity_order_uses_long_only_gtc_limit_order():
    broker = FakeBroker()

    response = submit_sandbox_equity_order(
        broker,
        symbol="AAA",
        quantity=4,
        limit_price=25.0,
    )

    assert response == {"order": {"id": 124, "status": "ok"}}
    assert broker.equity_orders == [{
        "symbol": "AAA",
        "quantity": 4,
        "limit_price": 25.0,
        "duration": "gtc",
    }]


def test_sandbox_order_uses_requested_underlying_symbol():
    quote = OptionQuote(
        symbol="TSLA270115C00300000",
        right="call",
        expiration=date(2027, 1, 15),
        strike=300,
        bid=2.4,
        ask=2.5,
    )
    broker = FakeBroker()

    submit_sandbox_order(
        {"action": "PAPER_BUY", "contract": quote.symbol, "quantity": 2},
        [quote],
        broker,
        symbol="TSLA",
    )

    assert broker.orders[0]["symbol"] == "TSLA"
    assert broker.orders[0]["quantity"] == 2


def test_run_cycle_uses_requested_symbol_and_budget(monkeypatch):
    class FakeMarket:
        def __init__(self):
            self.daily_symbol = None
            self.chain_symbol = None

        def get_daily_prices(self, symbol):
            self.daily_symbol = symbol
            return type(
                "DailyPrices",
                (),
                {"index": ["2026-12-08"], "__len__": lambda self: 1},
            )()

        def get_option_chain(self, symbol, today):
            self.chain_symbol = symbol
            return []

    market = FakeMarket()
    received = {}
    monkeypatch.setattr("paper_live_run.TradierData", lambda: market)
    monkeypatch.setattr(
        "paper_live_run.run_paper_signal",
        lambda **kwargs: (
            received.update(kwargs)
            or {"action": "NO_TRADE", "reason": "test", "signal": {}}
        ),
    )

    run_cycle(symbol="TSLA", max_trade_budget=2500)

    assert market.daily_symbol == "TSLA"
    assert market.chain_symbol == "TSLA"
    assert received["max_trade_budget"] == 2500
    assert received["account"].cash == 2500


def test_universe_cycle_keeps_scanning_and_respects_combined_budget(monkeypatch):
    class FakeMarket:
        def __init__(self):
            self.daily_symbols = []

        def get_top_liquid_nasdaq_symbols(self, limit):
            assert limit == 150
            return ["AAA", "BBB", "CCC"]

        def get_daily_prices(self, symbol):
            self.daily_symbols.append(symbol)
            return object()

        def get_option_chain(self, symbol, today):
            return [OptionQuote(
                symbol=f"{symbol}270115C00001000",
                right="call",
                expiration=today + timedelta(days=20),
                strike=10,
                bid=0.45,
                ask=0.50,
                delta=0.40,
                volume=100,
                open_interest=500,
            )]

    market = FakeMarket()
    budgets = []
    monkeypatch.setattr("paper_live_run.TradierData", lambda: market)
    monkeypatch.setattr(
        "paper_live_run.evaluate_signal",
        lambda prices: {"signal": "CALL_CANDIDATE", "reason": "test"},
    )

    def simulate_signal(
        daily_prices,
        option_chain,
        account,
        today,
        max_trade_budget,
    ):
        budgets.append(max_trade_budget)
        contract = option_chain[0]
        unit_cost = (
            (contract.bid + contract.ask) / 2 + account.slippage
        ) * 100 + account.fee
        if max_trade_budget < unit_cost:
            return {"action": "NO_TRADE", "reason": "budget too small"}
        account.buy_to_open(contract)
        return {
            "action": "PAPER_BUY",
            "contract": contract.symbol,
            "quantity": 1,
        }

    monkeypatch.setattr("paper_live_run.run_paper_signal", simulate_signal)
    broker = FakeBroker()

    submitted = run_universe_cycle(
        broker,
        max_total_budget=120,
        max_order_budget=100,
    )

    assert submitted == 2
    assert market.daily_symbols == ["AAA", "BBB", "CCC"]
    assert [order["symbol"] for order in broker.orders] == ["AAA", "BBB"]
    assert all(order["duration"] == "gtc" for order in broker.orders)
    assert [round(budget, 2) for budget in budgets] == [100, 69.35, 18.7]


def test_universe_cycle_skips_symbol_with_existing_position(monkeypatch, tmp_path):
    class FakeMarket:
        def __init__(self):
            self.daily_symbols = []

        def quotes(self, symbols):
            return {"quotes": {"quote": {
                "symbol": symbols[0],
                "bid": 1.0,
                "ask": 1.1,
            }}}

        def get_daily_prices(self, symbol):
            self.daily_symbols.append(symbol)
            return object()

    market = FakeMarket()
    monkeypatch.setattr("paper_live_run.TradierData", lambda: market)
    broker = FakeBroker()
    broker.positions = [{
        "class": "option",
        "symbol": "AAA270115C00001000",
        "underlying": "AAA",
        "quantity": 1,
        "cost_basis": 100,
    }]

    submitted = run_universe_cycle(
        broker,
        max_total_budget=1000,
        symbols=["AAA"],
        exit_state_path=tmp_path / "position_exit_state.json",
    )

    assert submitted == 0
    assert market.daily_symbols == []


def test_universe_cycle_does_not_reenter_symbol_closed_during_that_cycle(
    monkeypatch,
    tmp_path,
):
    option_symbol = "AAA270115C00001000"

    class FakeMarket:
        def __init__(self):
            self.daily_symbols = []

        def quotes(self, symbols):
            return {"quotes": {"quote": {
                "symbol": symbols[0],
                "bid": 0.9,
                "ask": 1.0,
            }}}

        def get_daily_prices(self, symbol):
            self.daily_symbols.append(symbol)
            return object()

        def get_option_chain(self, symbol, today):
            return [OptionQuote(
                symbol=option_symbol,
                right="call",
                expiration=today + timedelta(days=20),
                strike=10,
                bid=0.9,
                ask=1.0,
                delta=0.40,
                volume=100,
                open_interest=500,
            )]

    class ClosingBroker(FakeBroker):
        def __init__(self):
            super().__init__()
            self.entry_orders = []
            self.positions = [{
                "class": "option",
                "symbol": option_symbol,
                "underlying": "AAA",
                "quantity": 1,
                "cost_basis": 100,
            }]

        def submit_option_limit_order(self, **kwargs):
            if kwargs["side"] == "sell_to_close":
                self.account_orders = [{
                    "class": "option",
                    "symbol": "AAA",
                    "option_symbol": option_symbol,
                    "side": "sell_to_close",
                    "status": "filled",
                    "quantity": 1,
                    "exec_quantity": 1,
                    "avg_fill_price": 0.95,
                }]
                self.positions = []
                return {"order": {"id": 555, "status": "ok"}}
            self.entry_orders.append(kwargs)
            return {"order": {"id": 556, "status": "ok"}}

    market = FakeMarket()
    broker = ClosingBroker()
    monkeypatch.setattr("paper_live_run.TradierData", lambda: market)
    monkeypatch.setattr(
        "paper_live_run.evaluate_signal",
        lambda prices: {"signal": "CALL_CANDIDATE", "reason": "test"},
    )
    monkeypatch.setattr(
        "paper_live_run.run_paper_signal",
        lambda **kwargs: {
            "action": "PAPER_BUY",
            "contract": option_symbol,
            "quantity": 1,
        },
    )

    submitted = run_universe_cycle(
        broker,
        max_total_budget=1000,
        max_order_budget=1000,
        symbols=["AAA"],
        exit_state_path=tmp_path / "position_exit_state.json",
    )

    assert submitted == 0
    assert market.daily_symbols == []
    assert broker.entry_orders == []


def test_universe_cycle_skips_symbol_with_open_order(monkeypatch):
    class FakeMarket:
        def __init__(self):
            self.daily_symbols = []

        def get_daily_prices(self, symbol):
            self.daily_symbols.append(symbol)
            return object()

    market = FakeMarket()
    monkeypatch.setattr("paper_live_run.TradierData", lambda: market)
    broker = FakeBroker()
    broker.account_orders = [{
        "class": "option",
        "symbol": "AAA",
        "option_symbol": "AAA270115C00001000",
        "side": "buy_to_open",
        "status": "open",
        "quantity": 1,
        "price": 0.5,
    }]

    submitted = run_universe_cycle(
        broker,
        max_total_budget=1000,
        symbols=["AAA"],
    )

    assert submitted == 0
    assert market.daily_symbols == []


def test_bullish_signal_without_call_contract_submits_budgeted_stock_order(monkeypatch):
    class FakeMarket:
        def get_daily_prices(self, symbol):
            return object()

        def get_option_chain(self, symbol, today):
            raise RuntimeError("no usable option quotes")

        def get_stock_quote(self, symbol):
            return {"symbol": symbol, "bid": 24.9, "ask": 25.0}

    monkeypatch.setattr("paper_live_run.TradierData", FakeMarket)
    monkeypatch.setattr(
        "paper_live_run.evaluate_signal",
        lambda prices: {"signal": "CALL_CANDIDATE", "reason": "test"},
    )
    broker = FakeBroker()

    submitted = run_universe_cycle(
        broker,
        max_total_budget=500,
        max_order_budget=100,
        symbols=["AAA"],
    )

    assert submitted == 1
    assert broker.orders == []
    assert broker.equity_orders == [{
        "symbol": "AAA",
        "quantity": 4,
        "limit_price": 24.95,
        "duration": "gtc",
    }]


def test_bearish_signal_without_options_does_not_buy_stock(monkeypatch):
    class FakeMarket:
        def get_daily_prices(self, symbol):
            return object()

        def get_option_chain(self, symbol, today):
            raise RuntimeError("no usable option quotes")

        def get_stock_ask(self, symbol):
            raise AssertionError("bearish signals must not buy stock")

    monkeypatch.setattr("paper_live_run.TradierData", FakeMarket)
    monkeypatch.setattr(
        "paper_live_run.evaluate_signal",
        lambda prices: {"signal": "PUT_CANDIDATE", "reason": "test"},
    )
    broker = FakeBroker()

    submitted = run_universe_cycle(
        broker,
        max_total_budget=500,
        max_order_budget=100,
        symbols=["AAA"],
    )

    assert submitted == 0
    assert broker.equity_orders == []


def test_uncertain_stock_order_submission_stops_the_scan(monkeypatch):
    class FakeMarket:
        def get_daily_prices(self, symbol):
            return object()

        def get_option_chain(self, symbol, today):
            raise RuntimeError("no usable option quotes")

        def get_stock_quote(self, symbol):
            return {"symbol": symbol, "bid": 24.9, "ask": 25.0}

    class UncertainBroker(FakeBroker):
        def submit_equity_limit_order(self, **kwargs):
            raise requests.ConnectionError("connection lost")

    monkeypatch.setattr("paper_live_run.TradierData", FakeMarket)
    monkeypatch.setattr(
        "paper_live_run.evaluate_signal",
        lambda prices: {"signal": "CALL_CANDIDATE", "reason": "test"},
    )

    with pytest.raises(OrderSubmissionUncertainError):
        run_universe_cycle(
            UncertainBroker(),
            max_total_budget=500,
            max_order_budget=100,
            symbols=["AAA"],
        )


def test_existing_positions_and_pending_orders_reduce_total_budget():
    exposure, occupied = _account_exposure_and_symbols(
        orders=[{
            "class": "option",
            "symbol": "BBB",
            "option_symbol": "BBB270115C00001000",
            "side": "buy_to_open",
            "status": "open",
            "quantity": 3,
            "exec_quantity": 1,
            "price": 0.50,
        }],
        positions=[{
            "class": "option",
            "symbol": "AAA270115C00001000",
            "underlying": "AAA",
            "quantity": 1,
            "cost_basis": 100,
        }],
        symbols={"AAA", "BBB"},
    )

    assert exposure == 201.3
    assert occupied == {"AAA", "BBB"}


def test_equity_positions_and_pending_orders_reduce_combined_budget():
    exposure, occupied = _account_exposure_and_symbols(
        orders=[{
            "class": "equity",
            "symbol": "BBB",
            "side": "buy",
            "status": "open",
            "quantity": 3,
            "exec_quantity": 1,
            "price": 10,
        }],
        positions=[{
            "class": "stock",
            "symbol": "AAA",
            "quantity": 5,
            "cost_basis": 125,
        }],
        symbols={"AAA", "BBB"},
    )

    assert exposure == 145
    assert occupied == {"AAA", "BBB"}
