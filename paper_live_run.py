"""Tradier sandbox paper simulation with optional continuous GTC scanning."""

import argparse
from datetime import date, datetime, timezone
import json
import math
import re
import time
import traceback

import requests

from ai_order_supervisor import AIOrderSupervisor
from aapl_signals import evaluate_signal
from daily_email_report import DailyEmailReporter
from options_paper import OptionsPaperAccount
from order_pricing import midpoint_limit_price
from paper_runner import (
    DEFAULT_MAX_ORDER_BUDGET,
    DEFAULT_MAX_TRADE_BUDGET,
    run_paper_signal,
)
from position_manager import (
    EXIT_STATE_FILE,
    ORDER_REPRICE_INTERVAL_SECONDS,
    ExitOrderSubmissionUncertainError,
    PositionReconciliationError,
    manage_open_positions,
    reprice_open_orders,
)
from tradier_options_data import TradierData
from tradier_sandbox import TradierSandbox


class OrderSubmissionUncertainError(RuntimeError):
    """The broker's response did not confirm whether an order was accepted."""


def submit_sandbox_order(
    result,
    option_chain,
    broker,
    symbol="NVDA",
    duration="gtc",
):
    """Submit the selected paper signal as one sandbox limit order."""
    if result.get("action") != "PAPER_BUY":
        return None

    contract = next(
        (quote for quote in option_chain if quote.symbol == result["contract"]),
        None,
    )
    if contract is None:
        raise RuntimeError("Selected contract is missing from the fetched option chain")

    try:
        response = broker.submit_option_limit_order(
            symbol=symbol,
            option_symbol=contract.symbol,
            side="buy_to_open",
            quantity=result["quantity"],
            limit_price=midpoint_limit_price(
                contract.bid,
                contract.ask,
                "buy",
            ),
            duration=duration,
        )
    except requests.RequestException as exc:
        raise OrderSubmissionUncertainError(
            "Order submission outcome is unknown; check Tradier before restarting"
        ) from exc

    order = response.get("order") if isinstance(response, dict) else None
    if not isinstance(order, dict) or not order.get("id"):
        raise OrderSubmissionUncertainError(
            "Tradier did not confirm an order ID; check the account before retrying"
        )

    print("\nSANDBOX ORDER RESPONSE")
    print(json.dumps(response, indent=2, default=str))
    if str(order.get("status", "")).lower() in {"error", "rejected", "failed"}:
        print("Tradier rejected the GTC order.")
    else:
        print("GTC order submitted. Check Tradier for its status.")
    return response


def submit_sandbox_equity_order(
    broker,
    symbol,
    quantity,
    limit_price,
    duration="gtc",
):
    """Submit a long-only stock limit order to the Tradier sandbox."""
    try:
        response = broker.submit_equity_limit_order(
            symbol=symbol,
            quantity=quantity,
            limit_price=limit_price,
            duration=duration,
        )
    except requests.RequestException as exc:
        raise OrderSubmissionUncertainError(
            "Stock order submission outcome is unknown; check Tradier before restarting"
        ) from exc

    order = response.get("order") if isinstance(response, dict) else None
    if not isinstance(order, dict) or not order.get("id"):
        raise OrderSubmissionUncertainError(
            "Tradier did not confirm a stock order ID; check the account before retrying"
        )

    print("\nSANDBOX STOCK ORDER RESPONSE")
    print(json.dumps(response, indent=2, default=str))
    if str(order.get("status", "")).lower() in {"error", "rejected", "failed"}:
        print("Tradier rejected the GTC stock order.")
    else:
        print("GTC stock order submitted. Check Tradier for its status.")
    return response


def run_cycle(
    broker=None,
    symbol="NVDA",
    max_trade_budget=DEFAULT_MAX_ORDER_BUDGET,
):
    started = datetime.now(timezone.utc)
    today = date.today()
    market = TradierData()

    print(f"\nFetching daily {symbol} prices from Tradier sandbox...")
    daily_prices = market.get_daily_prices(symbol)
    print(f"Daily bars received: {len(daily_prices)}")
    print(f"Latest daily bar: {daily_prices.index[-1]}")

    print(f"\nFetching {symbol} option quotes from Tradier sandbox...")
    option_chain = market.get_option_chain(symbol=symbol, today=today)
    print(f"Usable option quotes received: {len(option_chain)}")

    calls = sum(q.right == "call" for q in option_chain)
    puts = sum(q.right == "put" for q in option_chain)
    print(f"Calls: {calls}")
    print(f"Puts: {puts}")

    account = OptionsPaperAccount(starting_cash=max_trade_budget)
    print("\nEvaluating paper signal...")
    result = run_paper_signal(
        daily_prices=daily_prices,
        option_chain=option_chain,
        account=account,
        today=today,
        max_trade_budget=max_trade_budget,
    )

    print("\nSIMULATION RESULT")
    print(json.dumps(result, indent=2, default=str))

    if broker is not None:
        submit_sandbox_order(result, option_chain, broker, symbol=symbol)

    print("\nACCOUNT SUMMARY")
    print(f"Simulated cash: ${account.cash:.2f}")
    print(f"Open positions: {len(account.positions)}")
    print(f"Realized P&L: ${account.realized_pnl:.2f}")
    print(f"Unrealized P&L: ${account.unrealized_pnl():.2f}")
    print(
        "Estimated account value: "
        f"${account.cash + account.unrealized_pnl():.2f}"
    )

    print("\nData source: Tradier sandbox (market data may be delayed).")
    if broker is None:
        print("No broker orders were sent.")
    print(f"Cycle started (UTC): {started.isoformat()}")
    return result.get("action") == "PAPER_BUY"


def _option_root(contract_symbol, symbols):
    if not contract_symbol:
        return None
    value = str(contract_symbol).upper()
    for symbol in sorted(symbols, key=len, reverse=True):
        suffix = value[len(symbol):] if value.startswith(symbol) else ""
        if re.fullmatch(r"\d{6}[CP]\d{8}", suffix):
            return symbol
    return None


def _looks_like_option_symbol(value):
    return bool(
        value
        and re.fullmatch(
            r"[A-Z0-9.\-]+\d{6}[CP]\d{8}",
            str(value).upper(),
        )
    )


def _record_symbol(record, symbols):
    for field in ("underlying", "root", "symbol"):
        value = record.get(field)
        if value and str(value).upper() in symbols:
            return str(value).upper()
    return _option_root(
        record.get("option_symbol") or record.get("symbol"),
        symbols,
    )


def _is_option_record(record, symbols):
    return (
        str(record.get("class", "")).lower() == "option"
        or bool(record.get("option_symbol"))
        or _looks_like_option_symbol(record.get("symbol"))
    )


def _is_equity_record(record):
    return str(record.get("class", "")).lower() in {"equity", "stock"}


def _number(value):
    if value is None:
        return None
    try:
        number = float(str(value).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _account_exposure_and_symbols(orders, positions, symbols, fee_per_contract=0.65):
    occupied = set()
    exposure = 0.0
    terminal_statuses = {
        "filled",
        "canceled",
        "cancelled",
        "rejected",
        "expired",
        "error",
    }

    for position in positions:
        symbol = _record_symbol(position, symbols)
        if symbol:
            occupied.add(symbol)
        if _is_option_record(position, symbols):
            quantity = _number(position.get("quantity"))
            if quantity is None:
                raise RuntimeError("Cannot calculate existing option-position quantity")
            if quantity == 0:
                continue
            cost_basis = _number(position.get("cost_basis"))
            if cost_basis is None:
                average_price = _number(
                    position.get("average_price") or position.get("avg_price")
                )
                if average_price is None:
                    raise RuntimeError(
                        "Cannot calculate existing option-position exposure"
                    )
                cost_basis = average_price * 100 * abs(quantity)
            exposure += abs(cost_basis)
        elif _is_equity_record(position):
            quantity = _number(position.get("quantity"))
            if quantity is None:
                raise RuntimeError("Cannot calculate existing stock-position quantity")
            if quantity == 0:
                continue
            cost_basis = _number(position.get("cost_basis"))
            if cost_basis is None or cost_basis <= 0:
                average_price = _number(
                    position.get("average_price") or position.get("avg_price")
                )
                if average_price is None or average_price <= 0:
                    raise RuntimeError(
                        "Cannot calculate existing stock-position exposure"
                    )
                cost_basis = average_price * abs(quantity)
            exposure += abs(cost_basis)

    for order in orders:
        status = str(order.get("status", "")).lower()
        if not status:
            raise RuntimeError("Tradier returned an order without a status")
        if status in terminal_statuses:
            continue

        symbol = _record_symbol(order, symbols)
        if symbol:
            occupied.add(symbol)
        side = str(order.get("side", "")).lower()
        if _is_option_record(order, symbols):
            if side != "buy_to_open":
                continue
            multiplier = 100
            fee = fee_per_contract
        elif _is_equity_record(order):
            if side != "buy":
                continue
            multiplier = 1
            fee = 0
        else:
            continue

        quantity = _number(order.get("quantity"))
        executed = _number(order.get("exec_quantity")) or 0
        price = _number(order.get("price") or order.get("limit_price"))
        if quantity is None or price is None or price <= 0:
            raise RuntimeError(
                "Cannot calculate exposure for an existing GTC option order"
            )
        remaining_quantity = max(0, quantity - executed)
        exposure += remaining_quantity * (price * multiplier + fee)

    return exposure, occupied


def _submit_bullish_stock_fallback(market, broker, symbol, budget):
    quote = market.get_stock_quote(symbol)
    ask = quote["ask"]
    limit_price = midpoint_limit_price(quote["bid"], ask, "buy")
    quantity = math.floor(budget / ask)
    if quantity < 1:
        print(
            f"{symbol} has no eligible call contract, and one share at "
            f"${ask:.2f} exceeds the available ${budget:.2f} order budget."
        )
        return None

    response = submit_sandbox_equity_order(
        broker=broker,
        symbol=symbol,
        quantity=quantity,
        limit_price=limit_price,
        duration="gtc",
    )
    status = str(response["order"].get("status", "")).lower()
    if status in {"error", "rejected", "failed"}:
        print(f"{symbol} stock order was rejected: {response['order']}")
        return None
    return quantity * ask


def run_universe_cycle(
    broker,
    max_total_budget=DEFAULT_MAX_TRADE_BUDGET,
    max_order_budget=DEFAULT_MAX_ORDER_BUDGET,
    symbols=None,
    exit_state_path=EXIT_STATE_FILE,
    market=None,
    reprice_callback=None,
):
    """Scan liquid Nasdaq symbols and submit eligible GTC entries within budget."""
    for label, amount in (
        ("max_total_budget", max_total_budget),
        ("max_order_budget", max_order_budget),
    ):
        if (
            isinstance(amount, bool)
            or not isinstance(amount, (int, float))
            or not math.isfinite(amount)
            or amount <= 0
        ):
            raise ValueError(f"{label} must be a positive finite number")

    market = market or TradierData()
    symbols = (
        [str(symbol).upper() for symbol in symbols]
        if symbols
        else market.get_top_liquid_nasdaq_symbols(limit=150)
    )
    if not symbols:
        raise RuntimeError("No Nasdaq symbols are available to scan")

    scan_universe = set(symbols)
    orders = broker.get_account_orders()
    positions = broker.get_account_positions()
    held_at_cycle_start = set()
    for position in positions:
        symbol = _record_symbol(position, scan_universe)
        if symbol:
            held_at_cycle_start.add(symbol)

    exit_orders = manage_open_positions(
        broker=broker,
        market=market,
        orders=orders,
        positions=positions,
        state_path=exit_state_path,
    )
    if exit_orders:
        orders = broker.get_account_orders()
        positions = broker.get_account_positions()

    exposure, occupied = _account_exposure_and_symbols(
        orders,
        positions,
        scan_universe,
    )
    occupied.update(held_at_cycle_start)
    remaining_budget = max(0.0, max_total_budget - exposure)

    print(
        f"\nScanning {len(symbols)} Nasdaq stocks/ETFs by average volume. "
        f"Existing option/equity exposure: ${exposure:.2f}; "
        f"budget remaining: ${remaining_budget:.2f}"
    )
    if remaining_budget <= 0:
        print("Combined exposure cap reached; no new orders will be submitted.")
        return 0

    today = date.today()
    signals = 0
    submitted = 0
    stock_fallbacks = 0
    skipped = 0
    last_reprice_at = time.monotonic()

    for symbol in symbols:
        if (
            reprice_callback is not None
            and time.monotonic() - last_reprice_at >= ORDER_REPRICE_INTERVAL_SECONDS
        ):
            reprice_callback()
            last_reprice_at = time.monotonic()
        if symbol in occupied:
            skipped += 1
            continue
        if remaining_budget <= 0:
            print("Combined exposure cap reached; remaining symbols skipped.")
            break

        try:
            daily_prices = market.get_daily_prices(symbol)
        except RuntimeError as exc:
            print(f"Skipping {symbol}: {exc}")
            continue
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in {400, 404, 422}:
                print(f"Skipping {symbol}: Tradier history unavailable (HTTP {status})")
                continue
            raise

        candidate = evaluate_signal(daily_prices)
        if not candidate.get("signal"):
            continue
        signals += 1

        option_chain = None
        option_chain_problem = None
        try:
            option_chain = market.get_option_chain(symbol=symbol, today=today)
        except RuntimeError as exc:
            option_chain_problem = str(exc)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status in {400, 404, 422}:
                option_chain_problem = f"option data unavailable (HTTP {status})"
            else:
                raise

        has_call_contract = any(
            quote.right.lower() == "call" for quote in (option_chain or [])
        )
        if option_chain_problem or not option_chain or (
            candidate.get("signal") == "CALL_CANDIDATE" and not has_call_contract
        ):
            if not option_chain_problem:
                option_chain_problem = "no call contracts in the returned option chain"
            print(f"{symbol} has a signal but {option_chain_problem}.")
            if candidate.get("signal") != "CALL_CANDIDATE":
                continue

            trade_budget = min(remaining_budget, max_order_budget)
            try:
                submitted_cost = _submit_bullish_stock_fallback(
                    market,
                    broker,
                    symbol,
                    trade_budget,
                )
            except OrderSubmissionUncertainError:
                raise
            except RuntimeError as exc:
                print(f"{symbol} stock fallback skipped: {exc}")
                continue
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in {400, 404, 422}:
                    print(
                        f"{symbol} stock fallback skipped: quote unavailable "
                        f"(HTTP {status})"
                    )
                    continue
                raise
            if submitted_cost is None:
                continue
            remaining_budget = max(0.0, remaining_budget - submitted_cost)
            occupied.add(symbol)
            submitted += 1
            stock_fallbacks += 1
            continue

        trade_budget = min(remaining_budget, max_order_budget)
        account = OptionsPaperAccount(starting_cash=trade_budget)
        result = run_paper_signal(
            daily_prices=daily_prices,
            option_chain=option_chain,
            account=account,
            today=today,
            max_trade_budget=trade_budget,
        )
        if result.get("action") != "PAPER_BUY":
            print(f"{symbol} signal skipped: {result.get('reason')}")
            continue

        response = submit_sandbox_order(
            result,
            option_chain,
            broker,
            symbol=symbol,
            duration="gtc",
        )
        order_status = str(response["order"].get("status", "")).lower()
        if order_status in {"error", "rejected", "failed"}:
            print(f"{symbol} order was rejected: {response['order']}")
            continue

        submitted_cost = (
            account.positions[0].contract.ask * 100 + account.fee
        ) * result["quantity"]
        remaining_budget = max(0.0, remaining_budget - submitted_cost)
        occupied.add(symbol)
        submitted += 1

    if (
        reprice_callback is not None
        and time.monotonic() - last_reprice_at >= ORDER_REPRICE_INTERVAL_SECONDS
    ):
        reprice_callback()

    print(
        f"Scan complete: {signals} strategy signals, {submitted} GTC orders "
        f"submitted ({stock_fallbacks} stock-share fallbacks), "
        f"{skipped} existing positions/orders skipped. "
        f"Estimated budget remaining: ${remaining_budget:.2f}"
    )
    return submitted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--watch",
        action="store_true",
        help="continuously scan Nasdaq's 150 most liquid symbols and submit GTC orders",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=900,
        help="seconds between checks in --watch mode (default: 900)",
    )
    parser.add_argument(
        "--symbol",
        help="scan only this ticker instead of the top-150 universe",
    )
    parser.add_argument(
        "--ai-supervisor",
        action="store_true",
        help="let an OpenAI-compatible model manage stuck open sandbox orders",
    )
    parser.add_argument(
        "--daily-email-report",
        action="store_true",
        help="email an AI-assisted daily fills and P&L report after market close",
    )
    parser.add_argument(
        "--max-trade-budget",
        "--max-total-budget",
        dest="max_trade_budget",
        type=float,
        default=DEFAULT_MAX_TRADE_BUDGET,
        help="maximum combined option/equity exposure across positions and pending orders (default: 100000)",
    )
    parser.add_argument(
        "--max-order-budget",
        type=float,
        default=DEFAULT_MAX_ORDER_BUDGET,
        help="maximum premium budget for each individual order (default: 10000)",
    )
    args = parser.parse_args()

    if args.interval_seconds < 60:
        parser.error("--interval-seconds must be at least 60")
    if not math.isfinite(args.max_trade_budget) or args.max_trade_budget <= 0:
        parser.error("--max-trade-budget must be a positive finite number")
    if not math.isfinite(args.max_order_budget) or args.max_order_budget <= 0:
        parser.error("--max-order-budget must be a positive finite number")

    print("=" * 55)
    if args.watch:
        if args.symbol:
            print(f"{args.symbol.upper()} TRADIER SANDBOX DATA PAPER SIMULATOR")
            print("Mode: WATCH — CONTINUOUS GTC ORDER SCAN FOR ONE SYMBOL")
        else:
            print("NASDAQ TRADIER SANDBOX DATA PAPER SIMULATOR")
            print("Mode: WATCH — TOP 150 MOST LIQUID STOCKS/ETFs, GTC ORDERS")
    else:
        print(f"{(args.symbol or 'NVDA').upper()} TRADIER SANDBOX DATA PAPER SIMULATOR")
        print("Mode: ONE-SHOT PAPER ONLY — NO ORDERS SENT")
    print("=" * 55)

    if not args.watch:
        run_cycle(
            symbol=(args.symbol or "NVDA").upper(),
            max_trade_budget=args.max_order_budget,
        )
        return

    broker = TradierSandbox()
    market = TradierData()
    watch_symbols = [args.symbol.upper()] if args.symbol else None
    ai_model = (
        AIOrderSupervisor()
        if args.ai_supervisor or args.daily_email_report
        else None
    )
    ai_supervisor = ai_model if args.ai_supervisor else None
    daily_reporter = (
        DailyEmailReporter(
            ai_summarizer=ai_model.summarize_daily_report,
        )
        if args.daily_email_report
        else None
    )

    def try_reprice_orders():
        if watch_symbols is None:
            return
        try:
            orders = broker.get_account_orders()
            positions = broker.get_account_positions()
            account_symbols = set(watch_symbols)
            for record in [*orders, *positions]:
                for field in ("underlying", "root", "symbol"):
                    value = record.get(field)
                    if value and not _looks_like_option_symbol(value):
                        account_symbols.add(str(value).upper())
                contract_symbol = str(
                    record.get("option_symbol") or record.get("symbol") or ""
                ).upper()
                match = re.fullmatch(r"([A-Z0-9.\-]+)\d{6}[CP]\d{8}", contract_symbol)
                if match:
                    account_symbols.add(match.group(1))
            manage_open_positions(
                broker=broker,
                market=market,
                orders=orders,
                positions=positions,
            )
            if daily_reporter is not None:
                daily_reporter.maybe_send(orders, positions, market)
            exposure, _ = _account_exposure_and_symbols(
                orders,
                positions,
                account_symbols,
            )
            replacement_reservations = 0.0

            def within_budgets(order, new_price):
                nonlocal exposure
                side = str(order.get("side", "")).lower()
                if side not in {"buy", "buy_to_open"}:
                    return True
                is_option = _is_option_record(order, set(watch_symbols))
                if not is_option and not _is_equity_record(order):
                    return False
                quantity = _number(order.get("quantity"))
                executed = _number(order.get("exec_quantity")) or 0
                current_price = _number(
                    order.get("price") or order.get("limit_price")
                )
                if (
                    quantity is None
                    or current_price is None
                    or current_price <= 0
                ):
                    return False
                multiplier = 100 if is_option else 1
                fee = 0.65 if is_option else 0.0
                order_budget = quantity * (new_price * multiplier + fee)
                if order_budget > args.max_order_budget:
                    return False
                remaining_quantity = max(0, quantity - executed)
                added_exposure = (
                    remaining_quantity
                    * (new_price - current_price)
                    * multiplier
                )
                if exposure + added_exposure > args.max_trade_budget:
                    return False
                exposure += added_exposure
                return True

            def within_replacement_budgets(
                order,
                new_price,
                new_quantity,
                replacing_existing,
            ):
                nonlocal replacement_reservations
                side = str(order.get("side", "")).lower()
                if side not in {"buy", "buy_to_open"}:
                    return True
                is_option = _is_option_record(order, set(watch_symbols))
                if not is_option and not _is_equity_record(order):
                    return False
                old_quantity = _number(order.get("quantity"))
                executed = _number(order.get("exec_quantity")) or 0
                old_price = _number(order.get("price") or order.get("limit_price"))
                if (
                    old_quantity is None
                    or old_price is None
                    or old_price <= 0
                    or new_quantity <= 0
                ):
                    return False
                multiplier = 100 if is_option else 1
                fee = 0.65 if is_option else 0.0
                candidate_exposure = new_quantity * (new_price * multiplier + fee)
                if candidate_exposure > args.max_order_budget:
                    return False
                existing_remaining = max(0, old_quantity - executed)
                base_exposure = exposure + replacement_reservations
                if replacing_existing:
                    base_exposure -= existing_remaining * (
                        old_price * multiplier + fee
                    )
                if base_exposure + candidate_exposure > args.max_trade_budget:
                    return False
                replacement_reservations += candidate_exposure
                return True

            reprice_open_orders(
                broker,
                market,
                symbols=watch_symbols,
                orders=orders,
                positions=positions,
                can_reprice=within_budgets,
                supervisor=ai_supervisor,
                can_replace=(
                    within_replacement_budgets
                    if ai_supervisor is not None
                    else None
                ),
            )
        except (
            OrderSubmissionUncertainError,
            ExitOrderSubmissionUncertainError,
            PositionReconciliationError,
        ):
            raise
        except Exception as exc:
            print(f"\nPOSITION CHECK/ORDER REPRICE ERROR (will retry): {exc}")
            traceback.print_exc()

    try:
        while True:
            try:
                if watch_symbols is None:
                    watch_symbols = market.get_top_liquid_nasdaq_symbols(limit=150)
                run_universe_cycle(
                    broker=broker,
                    max_total_budget=args.max_trade_budget,
                    max_order_budget=args.max_order_budget,
                    symbols=watch_symbols,
                    market=market,
                    reprice_callback=try_reprice_orders,
                )
            except (
                OrderSubmissionUncertainError,
                ExitOrderSubmissionUncertainError,
                PositionReconciliationError,
            ):
                raise
            except Exception as exc:
                print(f"\nSCAN ERROR (will retry): {exc}")
                traceback.print_exc()
            print(
                f"\nChecking again in {args.interval_seconds} seconds. "
                f"Open positions will be checked and limit orders repriced "
                f"every {ORDER_REPRICE_INTERVAL_SECONDS} seconds. "
                "Press Ctrl+C to stop."
            )
            deadline = time.monotonic() + args.interval_seconds
            while time.monotonic() < deadline:
                time.sleep(
                    min(
                        ORDER_REPRICE_INTERVAL_SECONDS,
                        max(0, deadline - time.monotonic()),
                    )
                )
                try_reprice_orders()
            if not args.symbol:
                watch_symbols = None
    except Exception as exc:
        print(f"\nRUN ERROR: {exc}")
        traceback.print_exc()
        raise


if __name__ == "__main__":
    main()
