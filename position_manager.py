"""Sandbox position exits and persistent profit-ladder state."""

import json
import math
import os
from pathlib import Path
import re

import requests

from order_pricing import midpoint_limit_price, next_working_limit_price


EXIT_STATE_FILE = "position_exit_state.json"
AI_SUPERVISOR_STATE_FILE = "ai_order_supervisor_state.json"
ORDER_REPRICE_INTERVAL_SECONDS = 15
OPTION_MULTIPLIER = 100
OPTION_EXIT_FEE_ESTIMATE = 0.65
PROFIT_LEVELS = ((0.05, 0.04), (0.10, 0.08), (0.15, 0.12), (0.25, 0.22))
TERMINAL_ORDER_STATUSES = {
    "filled",
    "canceled",
    "cancelled",
    "rejected",
    "expired",
    "error",
    "failed",
}


class ExitOrderSubmissionUncertainError(RuntimeError):
    """The broker may have accepted an exit order without confirming it."""


class PositionReconciliationError(RuntimeError):
    """Broker position quantities do not match persisted exit state."""


def _number(value):
    if value is None:
        return None
    try:
        number = float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _is_option(record):
    symbol = str(record.get("option_symbol") or record.get("symbol") or "").upper()
    return (
        str(record.get("class", "")).lower() == "option"
        or bool(record.get("option_symbol"))
        or bool(re.fullmatch(r"[A-Z0-9.\-]+\d{6}[CP]\d{8}", symbol))
    )


def _position_identity(position):
    option = _is_option(position)
    symbol = str(
        (position.get("option_symbol") or position.get("symbol"))
        if option
        else position.get("symbol") or ""
    ).upper()
    if not symbol:
        raise RuntimeError("Tradier returned a position without a symbol")
    asset_type = "option" if option else "equity"
    return symbol, asset_type


def _position_quantity(position):
    quantity = _number(position.get("quantity"))
    if quantity is None or quantity <= 0 or not quantity.is_integer():
        raise RuntimeError(
            "Position exits support positive whole-contract/share long positions only"
        )
    return int(quantity)


def _position_cost_basis(position, quantity, asset_type):
    cost_basis = _number(position.get("cost_basis"))
    if cost_basis is not None and cost_basis > 0:
        return cost_basis

    average_price = _number(
        position.get("average_price") or position.get("avg_price")
    )
    if average_price is None or average_price <= 0:
        raise RuntimeError(
            f"Cannot determine positive cost basis for {position.get('symbol')}"
        )
    multiplier = OPTION_MULTIPLIER if asset_type == "option" else 1
    return average_price * quantity * multiplier


def _order_symbol(order):
    if _is_option(order):
        return str(order.get("option_symbol") or order.get("symbol") or "").upper()
    return str(order.get("symbol") or "").upper()


def _close_side(asset_type):
    return "sell_to_close" if asset_type == "option" else "sell"


def _entry_side(asset_type):
    return "buy_to_open" if asset_type == "option" else "buy"


def _is_close_order(order, symbol, asset_type):
    return (
        _order_symbol(order) == symbol
        and str(order.get("side", "")).lower() == _close_side(asset_type)
    )


def _active_orders(orders, symbol, side, asset_type):
    active = []
    for order in orders:
        if (
            _order_symbol(order) != symbol
            or str(order.get("side", "")).lower() != side
        ):
            continue
        if _is_option(order) != (asset_type == "option"):
            continue
        status = str(order.get("status", "")).lower()
        if not status:
            raise RuntimeError(
                f"Tradier returned order {order.get('id')} without a status"
            )
        if status not in TERMINAL_ORDER_STATUSES:
            active.append(order)
    return active


def _order_execution(order, multiplier):
    executed = _number(order.get("exec_quantity")) or 0
    if executed <= 0:
        return 0, 0.0
    average_fill = _number(
        order.get("avg_fill_price")
        or order.get("average_fill_price")
        or order.get("avg_price")
    )
    if average_fill is None or average_fill <= 0:
        raise RuntimeError(
            f"Cannot reconcile filled exit order {order.get('id')}: "
            "Tradier returned no average fill price"
        )
    return executed, executed * average_fill * multiplier


def _load_state(path):
    state_path = Path(path)
    if not state_path.exists():
        return {"version": 1, "positions": {}}
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("version") != 1 or not isinstance(state.get("positions"), dict):
        raise ValueError(f"Unsupported position exit state in {state_path}")
    return state


def _save_state(path, state):
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = state_path.with_name(state_path.name + ".tmp")
    temporary_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temporary_path, state_path)


def _initial_order_fills(orders, symbol, asset_type, multiplier):
    fills = {}
    for order in orders:
        if not _is_close_order(order, symbol, asset_type):
            continue
        order_id = order.get("id")
        if order_id is None:
            raise RuntimeError("Tradier returned a close order without an ID")
        executed, notional = _order_execution(order, multiplier)
        fills[str(order_id)] = {
            "exec_quantity": executed,
            "notional": notional,
        }
    return fills


def _sync_filled_orders(state, orders, symbol, asset_type, multiplier):
    for order in orders:
        if not _is_close_order(order, symbol, asset_type):
            continue
        order_id = order.get("id")
        if order_id is None:
            raise RuntimeError("Tradier returned a close order without an ID")
        order_id = str(order_id)
        executed, notional = _order_execution(order, multiplier)
        previous = state["order_fills"].get(
            order_id,
            {"exec_quantity": 0, "notional": 0.0},
        )
        previous_quantity = previous["exec_quantity"]
        previous_notional = previous["notional"]
        if executed < previous_quantity or notional + 1e-8 < previous_notional:
            raise RuntimeError(f"Tradier exit-order fills moved backwards for {order_id}")
        quantity_delta = executed - previous_quantity
        notional_delta = max(0.0, notional - previous_notional)
        if quantity_delta:
            state["closed_quantity"] += quantity_delta
            state["realized_proceeds"] += notional_delta
        state["order_fills"][order_id] = {
            "exec_quantity": executed,
            "notional": notional,
        }


def _tranche_sizes(quantity):
    if quantity == 1:
        return (1, 0, 0)
    if quantity == 2:
        return (1, 0, 1)
    if quantity == 3:
        return (1, 1, 0)
    tranche = quantity // 4
    return (tranche, tranche, tranche)


def _desired_closed_quantity(initial_quantity, current_return):
    targets = _tranche_sizes(initial_quantity)
    desired = 0
    for (level, _), tranche in zip(PROFIT_LEVELS[:3], targets):
        if current_return >= level:
            desired += tranche
    return desired


def _active_close_orders(orders, symbol, asset_type):
    return _active_orders(
        orders,
        symbol,
        _close_side(asset_type),
        asset_type,
    )


def _pending_submission_matches(orders, symbol, asset_type, pending):
    quantity = _number(pending.get("quantity"))
    limit_price = _number(pending.get("limit_price"))
    if quantity is None or limit_price is None:
        return []

    matches = []
    for order in orders:
        if not _is_close_order(order, symbol, asset_type):
            continue
        order_quantity = _number(order.get("quantity"))
        order_price = _number(order.get("price") or order.get("limit_price"))
        if (
            order.get("id") is not None
            and order_quantity == quantity
            and order_price is not None
            and abs(order_price - limit_price) < 0.005
        ):
            matches.append(order)

    active_matches = [
        order
        for order in matches
        if str(order.get("status", "")).lower() not in TERMINAL_ORDER_STATUSES
    ]
    return active_matches if active_matches else matches


def _remaining_position_return(state, bid, quantity, asset_type):
    multiplier = OPTION_MULTIPLIER if asset_type == "option" else 1
    remaining_basis = (
        state["initial_cost_basis"]
        * quantity
        / state["initial_quantity"]
    )
    estimated_exit_fees = (
        OPTION_EXIT_FEE_ESTIMATE * quantity
        if asset_type == "option"
        else 0.0
    )
    liquidation_value = bid * quantity * multiplier
    return (liquidation_value - remaining_basis - estimated_exit_fees) / remaining_basis


def _campaign_net_profit(state, bid, quantity, asset_type):
    multiplier = OPTION_MULTIPLIER if asset_type == "option" else 1
    estimated_exit_fees = (
        OPTION_EXIT_FEE_ESTIMATE * state["initial_quantity"]
        if asset_type == "option"
        else 0.0
    )
    return (
        state["realized_proceeds"]
        + bid * quantity * multiplier
        - state["initial_cost_basis"]
        - estimated_exit_fees
    )


def _exit_quantity(state, current_return, campaign_net_profit, quantity):
    for threshold, pullback in reversed(PROFIT_LEVELS):
        if state["highest_return"] >= threshold and current_return <= pullback:
            return quantity, (
                f"profit retracement to {pullback:.0%} after reaching {threshold:.0%}"
            )

    if state["closed_quantity"] > 0 and campaign_net_profit <= 0:
        return quantity, "total campaign net P&L reached zero after partial sales"

    if current_return <= -0.05:
        return quantity, "net loss reached -5%"

    desired_closed = _desired_closed_quantity(
        state["initial_quantity"],
        current_return,
    )
    additional = desired_closed - state["closed_quantity"]
    if additional > 0:
        return min(additional, quantity), "profit ladder"
    return 0, None


def _quote_prices(quote, symbol):
    bid = _number(quote.get("bid"))
    ask = _number(quote.get("ask"))
    if bid is None or bid < 0 or ask is None or ask <= 0 or ask < bid:
        raise RuntimeError(f"Tradier returned no usable bid/ask for {symbol}")
    return bid, ask


def _submit_exit(broker, symbol, asset_type, quantity, limit_price):
    if limit_price <= 0:
        raise RuntimeError(
            f"Cannot submit a positive-price limit exit for {symbol}"
        )
    try:
        if asset_type == "option":
            response = broker.submit_option_limit_order(
                symbol=_underlying_symbol(symbol),
                option_symbol=symbol,
                side="sell_to_close",
                quantity=quantity,
                limit_price=limit_price,
                duration="day",
            )
        else:
            response = broker.submit_equity_limit_order(
                symbol=symbol,
                quantity=quantity,
                limit_price=limit_price,
                duration="day",
                side="sell",
            )
    except requests.RequestException as exc:
        raise ExitOrderSubmissionUncertainError(
            f"Exit submission outcome is unknown for {symbol}; check Tradier "
            "before restarting"
        ) from exc

    order = response.get("order") if isinstance(response, dict) else None
    if not isinstance(order, dict) or not order.get("id"):
        raise ExitOrderSubmissionUncertainError(
            f"Tradier did not confirm an exit order ID for {symbol}; "
            "check the account before restarting"
        )
    return response, order


def _underlying_symbol(option_symbol):
    match = re.fullmatch(r"([A-Z0-9.\-]+)\d{6}[CP]\d{8}", option_symbol)
    if not match:
        raise RuntimeError(f"Cannot determine underlying symbol for {option_symbol}")
    return match.group(1)


def _position_quantity_for_order(order, positions):
    symbol = _order_symbol(order)
    option = _is_option(order)
    for position in positions:
        if (
            _position_identity(position) == (symbol, "option" if option else "equity")
        ):
            return _position_quantity(position)
    return 0


def _pending_ai_replacement_symbols(state_path=AI_SUPERVISOR_STATE_FILE):
    path = Path(state_path)
    if not path.exists():
        return set()
    state = json.loads(path.read_text(encoding="utf-8"))
    pending = state.get("pending_replacements")
    if not isinstance(pending, dict):
        raise ValueError(f"Invalid AI supervisor state in {path}")
    return {
        _order_symbol(item.get("order", {}))
        for item in pending.values()
        if isinstance(item, dict) and isinstance(item.get("order"), dict)
    }


def _submit_replacement_order(broker, order, recommendation):
    symbol = _order_symbol(order)
    quantity = recommendation["quantity"]
    limit_price = recommendation["limit_price"]
    duration = order.get("duration") or "day"
    if _is_option(order):
        return broker.submit_option_limit_order(
            symbol=_underlying_symbol(symbol),
            option_symbol=symbol,
            side=str(order.get("side", "")).lower(),
            quantity=quantity,
            limit_price=limit_price,
            duration=duration,
        )
    return broker.submit_equity_limit_order(
        symbol=symbol,
        quantity=quantity,
        limit_price=limit_price,
        duration=duration,
        side=str(order.get("side", "")).lower(),
    )


def _process_pending_replacements(
    broker,
    supervisor,
    orders,
    positions,
    can_replace,
):
    terminal_statuses = TERMINAL_ORDER_STATUSES
    replaceable_statuses = {
        "canceled",
        "cancelled",
        "expired",
        "rejected",
        "error",
        "failed",
    }
    order_by_id = {
        str(order.get("id")): order
        for order in orders
        if order.get("id") is not None
    }

    for old_order_id, pending in list(supervisor.pending_replacements.items()):
        stage = pending.get("stage")
        old_order = pending["order"]
        recommendation = pending["recommendation"]

        if stage == "cancel_pending":
            current_order = order_by_id.get(str(old_order_id))
            if current_order is None:
                continue
            status = str(current_order.get("status", "")).lower()
            if status == "filled":
                supervisor.clear_replacement(old_order_id)
                print(
                    f"Order {old_order_id} filled during cancellation; "
                    "discarding its replacement."
                )
                continue
            if status not in replaceable_statuses:
                if supervisor.should_review(f"cancel-retry-{old_order_id}"):
                    try:
                        broker.cancel_order(old_order_id)
                        print(
                            f"Retried cancellation for order {old_order_id}; "
                            "waiting for broker confirmation."
                        )
                    except Exception as exc:
                        print(
                            f"Cancellation retry failed for order "
                            f"{old_order_id}: {exc}"
                        )
                continue
            supervisor.update_replacement_stage(
                old_order_id,
                "replacement_pending",
            )
            stage = "replacement_pending"

        if stage == "replacement_outcome_unknown":
            matches = [
                order
                for order in orders
                if str(order.get("id")) != str(old_order_id)
                if _order_symbol(order) == _order_symbol(old_order)
                and str(order.get("side", "")).lower()
                == str(old_order.get("side", "")).lower()
                and _number(order.get("quantity")) == recommendation["quantity"]
                and abs(
                    (_number(order.get("price") or order.get("limit_price")) or 0)
                    - recommendation["limit_price"]
                ) < 0.005
            ]
            if len(matches) == 1:
                supervisor.clear_replacement(old_order_id)
                print(
                    f"Recovered replacement for order {old_order_id} as "
                    f"broker order {matches[0].get('id')}."
                )
            continue

        if stage != "replacement_pending":
            continue

        side = str(old_order.get("side", "")).lower()
        if side in {"sell", "sell_to_close"}:
            available_quantity = _position_quantity_for_order(old_order, positions)
            if recommendation["quantity"] > available_quantity:
                supervisor.clear_replacement(old_order_id)
                print(
                    f"Discarding replacement for {old_order_id}: proposed "
                    f"quantity exceeds current position ({available_quantity})."
                )
                continue

        if can_replace is None or not can_replace(
            old_order,
            recommendation["limit_price"],
            recommendation["quantity"],
            False,
        ):
            print(
                f"Replacement for order {old_order_id} is waiting for "
                "position or budget validation."
            )
            continue

        try:
            response = _submit_replacement_order(
                broker,
                old_order,
                recommendation,
            )
        except requests.RequestException as exc:
            supervisor.update_replacement_stage(
                old_order_id,
                "replacement_outcome_unknown",
            )
            print(
                f"Replacement submission for {old_order_id} is uncertain: "
                f"{exc}. It will not be resubmitted automatically."
            )
            continue

        replacement_order = (
            response.get("order") if isinstance(response, dict) else None
        )
        if (
            not isinstance(replacement_order, dict)
            or not replacement_order.get("id")
            or str(replacement_order.get("status", "")).lower()
            in {"error", "rejected", "failed"}
        ):
            supervisor.update_replacement_stage(
                old_order_id,
                "replacement_outcome_unknown",
            )
            print(
                f"Replacement response for {old_order_id} was inconclusive; "
                "it will not be resubmitted automatically."
            )
            continue

        supervisor.clear_replacement(old_order_id)
        print(
            f"AI replacement submitted for {old_order_id} as order "
            f"{replacement_order['id']}: {recommendation['quantity']} at "
            f"${recommendation['limit_price']:.2f}."
        )


def reprice_open_orders(
    broker,
    market,
    symbols=None,
    batch_size=100,
    orders=None,
    positions=None,
    can_reprice=None,
    supervisor=None,
    can_replace=None,
):
    """Move supported open limit orders one cent toward the opposite quote."""
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or batch_size <= 0
    ):
        raise ValueError("batch_size must be a positive integer")

    managed_symbols = (
        {str(symbol).upper() for symbol in symbols}
        if symbols is not None
        else None
    )
    if managed_symbols is not None:
        positions = (
            broker.get_account_positions()
            if positions is None
            else positions
        )
        for position in positions:
            symbol, asset_type = _position_identity(position)
            managed_symbols.add(
                _underlying_symbol(symbol)
                if asset_type == "option"
                else symbol
            )

    candidates = []
    quote_symbols = []
    orders = broker.get_account_orders() if orders is None else orders
    if supervisor is not None and supervisor.pending_replacements:
        _process_pending_replacements(
            broker,
            supervisor,
            orders,
            positions or [],
            can_replace,
        )
    for order in orders:
        side = str(order.get("side", "")).lower()
        option = _is_option(order)
        if option:
            if side == "buy_to_open":
                direction = "buy"
            elif side == "sell_to_close":
                direction = "sell"
            else:
                continue
        elif side in {"buy", "sell"}:
            direction = side
        else:
            continue

        if str(order.get("type", "")).lower() != "limit":
            continue
        status = str(order.get("status", "")).lower()
        if not status:
            raise RuntimeError(
                f"Tradier returned order {order.get('id')} without a status"
            )
        if status in TERMINAL_ORDER_STATUSES:
            continue

        order_id = order.get("id")
        symbol = _order_symbol(order)
        underlying = _underlying_symbol(symbol) if option else symbol
        if managed_symbols is not None and underlying not in managed_symbols:
            continue
        current_price = _number(order.get("price") or order.get("limit_price"))
        if order_id is None or not symbol or current_price is None or current_price <= 0:
            raise RuntimeError("Tradier returned an incomplete open limit order")
        candidates.append((order_id, symbol, direction, current_price, order))
        quote_symbols.append(symbol)

    if not candidates:
        return 0

    quotes = {}
    unique_quote_symbols = list(dict.fromkeys(quote_symbols))
    for start in range(0, len(unique_quote_symbols), batch_size):
        batch = unique_quote_symbols[start:start + batch_size]
        payload = market.quotes(batch).get("quotes") or {}
        raw_quotes = payload.get("quote")
        if isinstance(raw_quotes, dict):
            raw_quotes = [raw_quotes]
        if not isinstance(raw_quotes, list):
            raise RuntimeError("Tradier returned position quotes in an unexpected format")
        quotes.update({
            str(quote.get("symbol", "")).upper(): quote
            for quote in raw_quotes
            if isinstance(quote, dict)
        })

    modified = 0
    for order_id, symbol, direction, current_price, order in candidates:
        if (
            supervisor is not None
            and str(order_id) in supervisor.pending_replacements
        ):
            continue
        quote = quotes.get(symbol)
        if quote is None:
            raise RuntimeError(f"Tradier returned no quote for open order {symbol}")
        bid, ask = _quote_prices(quote, symbol)
        new_price = next_working_limit_price(
            current_price,
            bid,
            ask,
            direction,
        )
        if new_price is None:
            if supervisor is None or not supervisor.should_review(order_id):
                continue
            position_quantity = _position_quantity_for_order(
                order,
                positions or [],
            )
            try:
                recommendation = supervisor.recommend(
                    order,
                    quote,
                    position_quantity,
                )
            except Exception as exc:
                print(f"AI supervisor could not review order {order_id}: {exc}")
                continue

            action = recommendation["action"]
            reason = recommendation.get("reason", "")
            if action == "hold":
                print(f"AI supervisor holds order {order_id}: {reason}")
                continue
            if action == "cancel":
                if str(order.get("side", "")).lower() in {
                    "sell",
                    "sell_to_close",
                }:
                    print(
                        f"AI cancellation of close order {order_id} rejected; "
                        "close orders must be replaced, not canceled alone."
                    )
                    continue
                try:
                    response = broker.cancel_order(order_id)
                except Exception as exc:
                    print(f"AI cancellation request failed for {order_id}: {exc}")
                    continue
                canceled_order = (
                    response.get("order") if isinstance(response, dict) else None
                )
                if (
                    isinstance(canceled_order, dict)
                    and str(canceled_order.get("status", "")).lower()
                    in {"error", "rejected", "failed"}
                ):
                    print(f"AI cancellation rejected for {order_id}: {canceled_order}")
                else:
                    print(
                        f"AI requested cancellation of order {order_id}: {reason}. "
                        "Waiting for broker confirmation."
                    )
                continue

            replacement_price = recommendation["limit_price"]
            replacement_quantity = recommendation["quantity"]
            if not bid <= replacement_price <= ask:
                print(
                    f"AI replacement for order {order_id} rejected: price must "
                    "remain within the current bid/ask."
                )
                continue
            side = str(order.get("side", "")).lower()
            if side in {"sell", "sell_to_close"} and (
                replacement_quantity > position_quantity
                or position_quantity <= 0
            ):
                print(
                    f"AI replacement for order {order_id} rejected: quantity "
                    f"exceeds current position ({position_quantity})."
                )
                continue
            if can_replace is None or not can_replace(
                order,
                replacement_price,
                replacement_quantity,
                True,
            ):
                print(
                    f"AI replacement for order {order_id} blocked by "
                    "position or budget limits."
                )
                continue

            supervisor.remember_replacement(order, recommendation)
            try:
                response = broker.cancel_order(order_id)
            except Exception as exc:
                print(
                    f"AI replacement for order {order_id} is queued, but "
                    f"cancellation outcome is uncertain: {exc}"
                )
                continue
            canceled_order = (
                response.get("order") if isinstance(response, dict) else None
            )
            if (
                isinstance(canceled_order, dict)
                and str(canceled_order.get("status", "")).lower()
                in {"error", "rejected", "failed"}
            ):
                supervisor.clear_replacement(order_id)
                print(f"AI replacement cancellation rejected: {canceled_order}")
            else:
                print(
                    f"AI replacement queued for order {order_id}: "
                    f"{replacement_quantity} at ${replacement_price:.2f}. "
                    "Waiting for confirmed cancellation."
                )
            continue
        if can_reprice is not None and not can_reprice(
            order,
            new_price,
        ):
            print(
                f"Order {order_id} price update blocked by the configured "
                "budget limit."
            )
            continue
        response = broker.modify_order(order_id, new_price)
        updated_order = response.get("order") if isinstance(response, dict) else None
        if not isinstance(updated_order, dict):
            raise RuntimeError(
                f"Tradier returned no order details after modifying order {order_id}"
            )
        status = str(updated_order.get("status", "")).lower()
        if status in {"error", "rejected", "failed"}:
            print(f"Order {order_id} price update rejected: {updated_order}")
            continue
        print(
            f"Modified {direction} order {order_id} for {symbol}: "
            f"${current_price:.2f} -> ${new_price:.2f}"
        )
        modified += 1
    return modified


def manage_open_positions(
    broker,
    market,
    orders,
    positions,
    state_path=EXIT_STATE_FILE,
    ai_supervisor_state_path=AI_SUPERVISOR_STATE_FILE,
):
    """Apply the sandbox stop and staged-exit rules to current long positions."""
    if not positions:
        return 0

    state = _load_state(state_path)
    ai_replacement_symbols = _pending_ai_replacement_symbols(
        ai_supervisor_state_path
    )
    managed = []
    quote_symbols = []

    for position in positions:
        symbol, asset_type = _position_identity(position)
        quantity = _position_quantity(position)
        cost_basis = _position_cost_basis(position, quantity, asset_type)
        multiplier = OPTION_MULTIPLIER if asset_type == "option" else 1
        if symbol in ai_replacement_symbols:
            print(
                f"Waiting for the AI-managed replacement workflow to finish "
                f"for {symbol}."
            )
            continue
        if _active_orders(orders, symbol, _entry_side(asset_type), asset_type):
            print(f"Waiting for the open entry order to finish for {symbol}.")
            continue

        entry = state["positions"].get(symbol)
        if entry is None:
            entry = {
                "asset_type": asset_type,
                "initial_quantity": quantity,
                "initial_cost_basis": cost_basis,
                "closed_quantity": 0,
                "realized_proceeds": 0.0,
                "highest_return": -1.0,
                "order_fills": _initial_order_fills(
                    orders,
                    symbol,
                    asset_type,
                    multiplier,
                ),
                "pending_submission": None,
                "pending_order_id": None,
            }
            state["positions"][symbol] = entry
        elif entry.get("asset_type") != asset_type:
            raise RuntimeError(f"Position type changed unexpectedly for {symbol}")

        if entry.get("pending_submission"):
            matching_orders = _pending_submission_matches(
                orders,
                symbol,
                asset_type,
                entry["pending_submission"],
            )
            if len(matching_orders) != 1:
                pending = entry["pending_submission"]
                if not pending.get("warning_reported"):
                    print(
                        f"Quarantining {symbol}: exit submission outcome is "
                        f"uncertain and {len(matching_orders)} matching "
                        "broker orders were found. No duplicate exit will "
                        "be submitted; other positions will continue."
                    )
                    pending["warning_reported"] = True
                continue
            recovered_order = matching_orders[0]
            entry["pending_submission"] = None
            entry["pending_order_id"] = str(recovered_order["id"])
            print(
                f"Recovered uncertain exit submission for {symbol} from "
                f"broker order {recovered_order['id']}."
            )

        _sync_filled_orders(entry, orders, symbol, asset_type, multiplier)
        expected_quantity = entry["initial_quantity"] - entry["closed_quantity"]
        if expected_quantity != quantity:
            if (
                expected_quantity == 0
                and quantity > 0
            ):
                print(
                    f"Starting a new exit-tracking campaign for {symbol}: "
                    "tracked inventory is zero; using the current broker position."
                )
                active_close_orders = _active_close_orders(
                    orders,
                    symbol,
                    asset_type,
                )
                entry.update({
                    "initial_quantity": quantity,
                    "initial_cost_basis": cost_basis,
                    "closed_quantity": 0,
                    "realized_proceeds": 0.0,
                    "highest_return": -1.0,
                    "order_fills": _initial_order_fills(
                        orders,
                        symbol,
                        asset_type,
                        multiplier,
                    ),
                    "pending_order_id": (
                        str(active_close_orders[0]["id"])
                        if active_close_orders
                        else None
                    ),
                })
                expected_quantity = quantity
            elif expected_quantity > quantity:
                active_close_orders = _active_close_orders(
                    orders,
                    symbol,
                    asset_type,
                )
                if not active_close_orders:
                    print(
                        f"Reconciling {symbol}: broker position is {quantity}, "
                        f"below tracked inventory of {expected_quantity}; "
                        "starting a new exit-tracking campaign from the "
                        "broker position."
                    )
                    entry.update({
                        "initial_quantity": quantity,
                        "initial_cost_basis": cost_basis,
                        "closed_quantity": 0,
                        "realized_proceeds": 0.0,
                        "highest_return": -1.0,
                        "order_fills": _initial_order_fills(
                            orders,
                            symbol,
                            asset_type,
                            multiplier,
                        ),
                        "pending_order_id": None,
                    })
                    expected_quantity = quantity
                else:
                    print(
                        f"Deferring exit management for {symbol}: broker "
                        f"position is {quantity}, but tracked inventory is "
                        f"{expected_quantity}; active close order(s) remain. "
                        "No new exit order was submitted."
                    )
                    continue
        if expected_quantity != quantity:
            raise PositionReconciliationError(
                f"Cannot reconcile {symbol}: broker position has {quantity}, "
                f"but tracked exit fills imply {expected_quantity}. "
                "No new exit order was submitted."
            )

        order_by_id = {
            str(order.get("id")): order
            for order in orders
            if order.get("id") is not None
        }
        pending_id = entry.get("pending_order_id")
        if pending_id is not None:
            pending_order = order_by_id.get(str(pending_id))
            if pending_order is None:
                entry["pending_order_id"] = None
            else:
                status = str(pending_order.get("status", "")).lower()
                if status in TERMINAL_ORDER_STATUSES:
                    entry["pending_order_id"] = None

        managed.append((position, symbol, asset_type, quantity, cost_basis))
        quote_symbols.append(symbol)

    _save_state(state_path, state)
    if not managed:
        return 0

    payload = market.quotes(quote_symbols).get("quotes") or {}
    raw_quotes = payload.get("quote")
    if raw_quotes is None:
        raise RuntimeError("Tradier returned no quotes for open positions")
    if isinstance(raw_quotes, dict):
        raw_quotes = [raw_quotes]
    if not isinstance(raw_quotes, list):
        raise RuntimeError("Tradier returned position quotes in an unexpected format")
    quotes = {
        str(quote.get("symbol", "")).upper(): quote
        for quote in raw_quotes
        if isinstance(quote, dict)
    }

    submitted = 0
    for _, symbol, asset_type, quantity, _ in managed:
        quote = quotes.get(symbol)
        if quote is None:
            raise RuntimeError(f"Tradier returned no quote for open position {symbol}")
        bid, ask = _quote_prices(quote, symbol)
        entry = state["positions"][symbol]
        current_return = _remaining_position_return(
            entry,
            bid,
            quantity,
            asset_type,
        )
        campaign_net_profit = _campaign_net_profit(
            entry,
            bid,
            quantity,
            asset_type,
        )
        entry["highest_return"] = max(entry["highest_return"], current_return)
        _save_state(state_path, state)

        active_orders = _active_close_orders(orders, symbol, asset_type)
        if entry.get("pending_order_id") is not None or active_orders:
            continue

        exit_quantity, reason = _exit_quantity(
            entry,
            current_return,
            campaign_net_profit,
            quantity,
        )
        print(
            f"\nPosition {symbol}: remaining return {current_return:.2%}; "
            f"campaign net P&L ${campaign_net_profit:.2f}; "
            f"highest observed {entry['highest_return']:.2%}"
        )
        if exit_quantity <= 0:
            continue

        limit_price = (
            bid
            if reason == "net loss reached -5%" and bid > 0
            else midpoint_limit_price(bid, ask, "sell")
        )
        entry["pending_submission"] = {
            "quantity": exit_quantity,
            "limit_price": limit_price,
            "reason": reason,
        }
        _save_state(state_path, state)
        try:
            response, order = _submit_exit(
                broker,
                symbol,
                asset_type,
                exit_quantity,
                limit_price,
            )
        except ExitOrderSubmissionUncertainError as exc:
            entry["pending_submission"]["warning_reported"] = True
            _save_state(state_path, state)
            print(
                f"Quarantining {symbol}: {exc}. No duplicate exit will be "
                "submitted; other positions will continue."
            )
            continue
        status = str(order.get("status", "")).lower()
        if status in {"error", "rejected", "failed"}:
            entry["pending_submission"] = None
            _save_state(state_path, state)
            print(f"Exit order rejected for {symbol}: {order}")
            continue

        order_id = str(order["id"])
        entry["pending_submission"] = None
        entry["pending_order_id"] = order_id
        _sync_filled_orders(entry, [order], symbol, asset_type, multiplier)
        print(
            f"Submitted sandbox exit for {symbol}: {exit_quantity} "
            f"at limit ${limit_price:.2f} ({reason})."
        )
        print(json.dumps(response, indent=2, default=str))
        _save_state(state_path, state)
        submitted += 1

    return submitted
