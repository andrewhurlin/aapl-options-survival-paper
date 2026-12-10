import json

import pytest

from position_manager import (
    PositionReconciliationError,
    manage_open_positions,
    reprice_open_orders,
)


class FakeMarket:
    def __init__(self, bid):
        self.bid = bid

    def quotes(self, symbols):
        return {
            "quotes": {
                "quote": [
                    {"symbol": symbol, "bid": self.bid, "ask": self.bid + 0.1}
                    for symbol in symbols
                ]
            }
        }


class FakeBroker:
    def __init__(self):
        self.option_orders = []
        self.equity_orders = []

    def submit_option_limit_order(self, **kwargs):
        self.option_orders.append(kwargs)
        return {"order": {"id": len(self.option_orders), "status": "open"}}

    def submit_equity_limit_order(self, **kwargs):
        self.equity_orders.append(kwargs)
        return {"order": {"id": len(self.equity_orders), "status": "open"}}


def option_position(quantity, cost_basis):
    return {
        "class": "option",
        "symbol": "KDP270115C00030000",
        "underlying": "KDP",
        "quantity": quantity,
        "cost_basis": cost_basis,
    }


def test_profit_ladder_submits_midpoint_and_persists_pending_order(tmp_path):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    assert submitted == 1
    assert broker.option_orders == [{
        "symbol": "KDP",
        "option_symbol": "KDP270115C00030000",
        "side": "sell_to_close",
        "quantity": 1,
        "limit_price": 2.69,
        "duration": "day",
    }]
    state = json.loads(state_path.read_text())
    assert state["positions"]["KDP270115C00030000"]["pending_order_id"] == "1"


def test_stop_loss_submits_at_bid_to_prioritize_execution(tmp_path):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.2),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    assert submitted == 1
    assert broker.option_orders[0]["quantity"] == 4
    assert broker.option_orders[0]["limit_price"] == 2.2


def test_retracement_closes_remainder_after_filled_partial_sale(tmp_path):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"
    symbol = "KDP270115C00030000"

    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.59),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "filled",
            "quantity": 1,
            "exec_quantity": 1,
            "avg_fill_price": 2.64,
        }],
        positions=[option_position(3, 750)],
        state_path=state_path,
    )

    assert submitted == 1
    assert broker.option_orders[1]["quantity"] == 3
    assert broker.option_orders[1]["side"] == "sell_to_close"


def test_remaining_return_triggers_next_tranche_despite_lower_campaign_return(
    tmp_path,
):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"
    symbol = "KDP270115C00030000"

    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )
    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.76),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "filled",
            "quantity": 1,
            "exec_quantity": 1,
            "avg_fill_price": 2.64,
        }],
        positions=[option_position(3, 750)],
        state_path=state_path,
    )

    assert broker.option_orders[1]["quantity"] == 1
    assert broker.option_orders[1]["limit_price"] == 2.81


def test_campaign_safety_closes_remainder_when_estimated_pnl_turns_negative(
    tmp_path,
):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"
    symbol = "KDP270115C00030000"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 4,
                "initial_cost_basis": 1000,
                "closed_quantity": 1,
                "realized_proceeds": 264,
                "highest_return": 0.0,
                "order_fills": {
                    "1": {"exec_quantity": 1, "notional": 264},
                },
                "pending_submission": None,
                "pending_order_id": None,
            },
        },
    }))
    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.46),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "filled",
            "quantity": 1,
            "exec_quantity": 1,
            "avg_fill_price": 2.64,
        }],
        positions=[option_position(3, 750)],
        state_path=state_path,
    )

    assert broker.option_orders[0]["quantity"] == 3


def test_pending_close_order_prevents_duplicate_submission(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"

    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.59),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "open",
            "quantity": 1,
            "exec_quantity": 0,
            "price": 2.64,
        }],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    assert submitted == 0
    assert len(broker.option_orders) == 1


def test_ai_replacement_intent_blocks_automatic_exit_for_same_position(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    supervisor_state_path = tmp_path / "ai_order_supervisor_state.json"
    supervisor_state_path.write_text(json.dumps({
        "pending_replacements": {
            "12": {
                "order": {
                    "id": 12,
                    "class": "option",
                    "option_symbol": symbol,
                    "side": "sell_to_close",
                },
                "recommendation": {
                    "action": "replace",
                    "quantity": 1,
                    "limit_price": 2.65,
                },
                "stage": "replacement_pending",
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=tmp_path / "position_exit_state.json",
        ai_supervisor_state_path=supervisor_state_path,
    )

    assert submitted == 0
    assert broker.option_orders == []


def test_unknown_exit_submission_recovers_matching_broker_order(tmp_path):
    broker = FakeBroker()
    symbol = "MRNA261218C00237500"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 8,
                "initial_cost_basis": 1000,
                "closed_quantity": 2,
                "realized_proceeds": 200,
                "highest_return": 0.1,
                "order_fills": {},
                "pending_submission": {
                    "quantity": 2,
                    "limit_price": 13.6,
                    "reason": "profit ladder",
                },
                "pending_order_id": None,
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(13.5),
        orders=[{
            "id": 123,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "open",
            "quantity": 2,
            "exec_quantity": 0,
            "price": 13.6,
        }],
        positions=[{
            "class": "option",
            "option_symbol": symbol,
            "quantity": 6,
            "cost_basis": 750,
        }],
        state_path=state_path,
    )

    entry = json.loads(state_path.read_text())["positions"][symbol]
    assert submitted == 0
    assert entry["pending_submission"] is None
    assert entry["pending_order_id"] == "123"
    assert broker.option_orders == []


def test_unmatched_uncertain_exit_is_quarantined_without_stopping_other_positions(
    tmp_path,
):
    broker = FakeBroker()
    uncertain_symbol = "MRNA261218C00237500"
    healthy_symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            uncertain_symbol: {
                "asset_type": "option",
                "initial_quantity": 8,
                "initial_cost_basis": 1000,
                "closed_quantity": 2,
                "realized_proceeds": 200,
                "highest_return": 0.1,
                "order_fills": {},
                "pending_submission": {
                    "quantity": 2,
                    "limit_price": 13.6,
                    "reason": "profit ladder",
                },
                "pending_order_id": None,
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.2),
        orders=[],
        positions=[
            {
                "class": "option",
                "option_symbol": uncertain_symbol,
                "quantity": 6,
                "cost_basis": 750,
            },
            option_position(4, 1000),
        ],
        state_path=state_path,
    )

    state = json.loads(state_path.read_text())["positions"]
    assert submitted == 1
    assert broker.option_orders[0]["option_symbol"] == healthy_symbol
    assert state[uncertain_symbol]["pending_submission"]["warning_reported"]


def test_new_uncertain_exit_submission_does_not_abort_position_management(
    tmp_path,
):
    class UncertainBroker(FakeBroker):
        def submit_option_limit_order(self, **kwargs):
            self.option_orders.append(kwargs)
            return {}

    broker = UncertainBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2.2),
        orders=[],
        positions=[option_position(4, 1000)],
        state_path=state_path,
    )

    entry = json.loads(state_path.read_text())["positions"][symbol]
    assert submitted == 0
    assert entry["pending_submission"]["warning_reported"]
    assert entry["pending_order_id"] is None


def test_open_orders_reprice_one_cent_toward_the_quote():
    class WorkingBroker:
        def __init__(self):
            self.orders = [
                {
                    "id": 11,
                    "class": "option",
                    "option_symbol": "KDP270115C00030000",
                    "side": "buy_to_open",
                    "type": "limit",
                    "status": "open",
                    "price": 2.45,
                },
                {
                    "id": 12,
                    "class": "option",
                    "option_symbol": "KDP270115P00030000",
                    "side": "sell_to_close",
                    "type": "limit",
                    "status": "open",
                    "price": 2.45,
                },
            ]
            self.modified = []

        def get_account_orders(self):
            return self.orders

        def modify_order(self, order_id, limit_price):
            self.modified.append((order_id, limit_price))
            return {"order": {"id": order_id, "status": "open"}}

    broker = WorkingBroker()

    modified = reprice_open_orders(broker, FakeMarket(2.4))

    assert modified == 2
    assert broker.modified == [(11, 2.46), (12, 2.44)]


def test_ai_replacement_waits_for_confirmed_cancel_then_submits_once(tmp_path):
    class FakeSupervisor:
        def __init__(self):
            self.pending_replacements = {}

        def should_review(self, _order_id):
            return True

        def recommend(self, _order, _quote, _position_quantity):
            return {
                "action": "replace",
                "quantity": 2,
                "limit_price": 2.45,
                "reason": "adjust order size and price",
            }

        def remember_replacement(self, order, recommendation):
            self.pending_replacements[str(order["id"])] = {
                "order": order,
                "recommendation": recommendation,
                "stage": "cancel_pending",
            }

        def update_replacement_stage(self, order_id, stage):
            self.pending_replacements[str(order_id)]["stage"] = stage

        def clear_replacement(self, order_id):
            self.pending_replacements.pop(str(order_id), None)

    class OrderBroker(FakeBroker):
        def __init__(self):
            super().__init__()
            self.cancelled = []

        def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return {"order": {"id": order_id, "status": "ok"}}

    broker = OrderBroker()
    supervisor = FakeSupervisor()
    order = {
        "id": 11,
        "class": "option",
        "option_symbol": "KDP270115C00030000",
        "side": "buy_to_open",
        "type": "limit",
        "status": "open",
        "quantity": 1,
        "exec_quantity": 0,
        "price": 2.50,
        "duration": "gtc",
    }

    assert reprice_open_orders(
        broker,
        FakeMarket(2.4),
        orders=[order],
        positions=[],
        supervisor=supervisor,
        can_replace=lambda *_args: True,
    ) == 0
    assert broker.cancelled == [11]
    assert broker.option_orders == []

    canceled_order = {**order, "status": "canceled"}
    reprice_open_orders(
        broker,
        FakeMarket(2.4),
        orders=[canceled_order],
        positions=[],
        supervisor=supervisor,
        can_replace=lambda *_args: True,
    )

    assert broker.option_orders == [{
        "symbol": "KDP",
        "option_symbol": "KDP270115C00030000",
        "side": "buy_to_open",
        "quantity": 2,
        "limit_price": 2.45,
        "duration": "gtc",
    }]
    assert supervisor.pending_replacements == {}


def test_ai_replacement_cannot_sell_more_than_the_current_position():
    class FakeSupervisor:
        pending_replacements = {}

        def should_review(self, _order_id):
            return True

        def recommend(self, _order, _quote, _position_quantity):
            return {
                "action": "replace",
                "quantity": 4,
                "limit_price": 2.4,
                "reason": "increase close quantity",
            }

    class OrderBroker(FakeBroker):
        def __init__(self):
            super().__init__()
            self.cancelled = []

        def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return {"order": {"id": order_id, "status": "ok"}}

    broker = OrderBroker()
    order = {
        "id": 12,
        "class": "option",
        "option_symbol": "KDP270115C00030000",
        "side": "sell_to_close",
        "type": "limit",
        "status": "open",
        "quantity": 2,
        "exec_quantity": 0,
        "price": 2.4,
    }

    reprice_open_orders(
        broker,
        FakeMarket(2.4),
        orders=[order],
        positions=[option_position(3, 750)],
        supervisor=FakeSupervisor(),
        can_replace=lambda *_args: True,
    )

    assert broker.cancelled == []
    assert broker.option_orders == []


def test_ai_cannot_cancel_close_order_without_a_replacement():
    class FakeSupervisor:
        pending_replacements = {}

        def should_review(self, _order_id):
            return True

        def recommend(self, _order, _quote, _position_quantity):
            return {
                "action": "cancel",
                "reason": "cancel the close order",
            }

    class OrderBroker(FakeBroker):
        def __init__(self):
            super().__init__()
            self.cancelled = []

        def cancel_order(self, order_id):
            self.cancelled.append(order_id)
            return {"order": {"id": order_id, "status": "ok"}}

    broker = OrderBroker()
    order = {
        "id": 13,
        "class": "option",
        "option_symbol": "KDP270115C00030000",
        "side": "sell_to_close",
        "type": "limit",
        "status": "open",
        "quantity": 2,
        "exec_quantity": 0,
        "price": 2.4,
    }

    reprice_open_orders(
        broker,
        FakeMarket(2.4),
        orders=[order],
        positions=[option_position(3, 750)],
        supervisor=FakeSupervisor(),
        can_replace=lambda *_args: True,
    )

    assert broker.cancelled == []


def test_open_orders_stop_repricing_at_the_opposite_quote():
    class WorkingBroker:
        def get_account_orders(self):
            return [
                {
                    "id": 11,
                    "class": "option",
                    "option_symbol": "KDP270115C00030000",
                    "side": "buy_to_open",
                    "type": "limit",
                    "status": "open",
                    "price": 2.50,
                },
                {
                    "id": 12,
                    "class": "option",
                    "option_symbol": "KDP270115P00030000",
                    "side": "sell_to_close",
                    "type": "limit",
                    "status": "open",
                    "price": 2.40,
                },
            ]

        def modify_order(self, order_id, limit_price):
            raise AssertionError("an order at the touch should not be modified")

    assert reprice_open_orders(WorkingBroker(), FakeMarket(2.4)) == 0


def test_open_order_repricing_can_be_blocked_by_a_budget_guard():
    class WorkingBroker:
        def __init__(self):
            self.modified = []

        def get_account_orders(self):
            return [
                {
                    "id": 11,
                    "class": "option",
                    "option_symbol": "KDP270115C00030000",
                    "side": "buy_to_open",
                    "type": "limit",
                    "status": "open",
                    "price": 2.45,
                },
                {
                    "id": 12,
                    "class": "option",
                    "option_symbol": "KDP270115P00030000",
                    "side": "sell_to_close",
                    "type": "limit",
                    "status": "open",
                    "price": 2.45,
                },
            ]

        def modify_order(self, order_id, limit_price):
            self.modified.append((order_id, limit_price))
            return {"order": {"id": order_id, "status": "open"}}

    broker = WorkingBroker()

    modified = reprice_open_orders(
        broker,
        FakeMarket(2.4),
        can_reprice=lambda order, _price: order["side"] == "sell_to_close",
    )

    assert modified == 1
    assert broker.modified == [(12, 2.44)]


def test_position_quantity_mismatch_is_a_reconciliation_error(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 1,
                "initial_cost_basis": 100,
                "closed_quantity": 0,
                "realized_proceeds": 0,
                "highest_return": 0,
                "order_fills": {},
                "pending_submission": None,
                "pending_order_id": None,
            },
        },
    }))

    with pytest.raises(PositionReconciliationError, match="broker position has 2"):
        manage_open_positions(
            broker=broker,
            market=FakeMarket(1),
            orders=[],
            positions=[option_position(2, 200)],
            state_path=state_path,
        )

    assert broker.option_orders == []


def test_lower_broker_quantity_with_active_close_order_skips_position(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 4,
                "initial_cost_basis": 400,
                "closed_quantity": 0,
                "realized_proceeds": 0,
                "highest_return": 0,
                "order_fills": {},
                "pending_submission": None,
                "pending_order_id": "1",
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(1),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "open",
            "quantity": 4,
            "exec_quantity": 0,
        }],
        positions=[option_position(2, 200)],
        state_path=state_path,
    )

    assert submitted == 0
    assert broker.option_orders == []


def test_lower_broker_quantity_restarts_tracking_when_no_close_order_is_active(
    tmp_path,
):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 4,
                "initial_cost_basis": 400,
                "closed_quantity": 0,
                "realized_proceeds": 0,
                "highest_return": 0,
                "order_fills": {},
                "pending_submission": None,
                "pending_order_id": "old-order",
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(1),
        orders=[],
        positions=[option_position(2, 200)],
        state_path=state_path,
    )

    state = json.loads(state_path.read_text())["positions"][symbol]
    assert submitted == 0
    assert state["initial_quantity"] == 2
    assert state["initial_cost_basis"] == 200
    assert state["closed_quantity"] == 0
    assert state["realized_proceeds"] == 0
    assert state["pending_order_id"] is None
    assert broker.option_orders == []


def test_fully_closed_campaign_resets_when_position_is_reopened(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 1,
                "initial_cost_basis": 100,
                "closed_quantity": 1,
                "realized_proceeds": 120,
                "highest_return": 0.2,
                "order_fills": {
                    "1": {"exec_quantity": 1, "notional": 120},
                },
                "pending_submission": None,
                "pending_order_id": None,
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(2),
        orders=[{
            "id": 1,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "filled",
            "quantity": 1,
            "exec_quantity": 1,
            "avg_fill_price": 1.2,
        }],
        positions=[option_position(2, 400)],
        state_path=state_path,
    )

    state = json.loads(state_path.read_text())["positions"][symbol]
    assert submitted == 0
    assert state["initial_quantity"] == 2
    assert state["initial_cost_basis"] == 400
    assert state["closed_quantity"] == 0
    assert state["realized_proceeds"] == 0
    assert state["order_fills"]["1"] == {
        "exec_quantity": 1,
        "notional": 120,
    }
    assert broker.option_orders == []


def test_reopened_position_rebases_while_active_close_order_remains_tracked(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    state_path.write_text(json.dumps({
        "version": 1,
        "positions": {
            symbol: {
                "asset_type": "option",
                "initial_quantity": 1,
                "initial_cost_basis": 100,
                "closed_quantity": 1,
                "realized_proceeds": 120,
                "highest_return": 0.2,
                "order_fills": {},
                "pending_submission": None,
                "pending_order_id": None,
            },
        },
    }))

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(1),
        orders=[{
            "id": 2,
            "class": "option",
            "option_symbol": symbol,
            "side": "sell_to_close",
            "status": "open",
            "quantity": 1,
            "exec_quantity": 0,
        }],
        positions=[option_position(2, 200)],
        state_path=state_path,
    )

    state = json.loads(state_path.read_text())["positions"][symbol]
    assert submitted == 0
    assert state["initial_quantity"] == 2
    assert state["closed_quantity"] == 0
    assert state["pending_order_id"] == "2"
    assert state["order_fills"]["2"] == {
        "exec_quantity": 0,
        "notional": 0,
    }
    assert broker.option_orders == []


def test_small_position_uses_whole_contract_tranches(tmp_path):
    broker = FakeBroker()
    symbol = "KDP270115C00030000"
    state_path = tmp_path / "position_exit_state.json"
    positions = [option_position(3, 750)]

    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.64),
        orders=[],
        positions=positions,
        state_path=state_path,
    )

    assert broker.option_orders[0]["quantity"] == 1
    positions = [option_position(2, 500)]
    orders = [{
        "id": 1,
        "class": "option",
        "option_symbol": symbol,
        "side": "sell_to_close",
        "status": "filled",
        "quantity": 1,
        "exec_quantity": 1,
        "avg_fill_price": 2.64,
    }]
    manage_open_positions(
        broker=broker,
        market=FakeMarket(2.82),
        orders=orders,
        positions=positions,
        state_path=state_path,
    )
    assert broker.option_orders[1]["quantity"] == 1


def test_equity_profit_exit_submits_a_sell_limit_order(tmp_path):
    broker = FakeBroker()
    state_path = tmp_path / "position_exit_state.json"

    submitted = manage_open_positions(
        broker=broker,
        market=FakeMarket(27),
        orders=[],
        positions=[{
            "class": "equity",
            "symbol": "KDP",
            "quantity": 4,
            "cost_basis": 100,
        }],
        state_path=state_path,
    )

    assert submitted == 1
    assert broker.equity_orders == [{
        "symbol": "KDP",
        "quantity": 1,
        "limit_price": 27.05,
        "duration": "day",
        "side": "sell",
    }]
