"""Connect bullish/bearish AAPL signals to the options paper simulator."""

from aapl_signals import evaluate_signal
from options_paper import OptionsPaperAccount


DEFAULT_MAX_TRADE_BUDGET = 100_000.0
DEFAULT_MAX_ORDER_BUDGET = 10_000.0


def run_paper_signal(
    daily_prices,
    option_chain,
    account,
    today,
    max_trade_budget=None,
):
    """Evaluate signals and simulate a call or put entry."""

    if not isinstance(account, OptionsPaperAccount):
        raise TypeError("account must be an OptionsPaperAccount")

    signal = evaluate_signal(daily_prices)
    candidate = signal.get("signal")

    right_by_signal = {
        "CALL_CANDIDATE": "call",
        "PUT_CANDIDATE": "put",
    }

    right = right_by_signal.get(candidate)

    if right is None:
        return {
            "action": "NO_TRADE",
            "reason": signal["reason"],
            "signal": signal,
        }

    if account.positions:
        return {
            "action": "NO_TRADE",
            "reason": "An options position is already open",
            "signal": signal,
        }

    contract = account.choose_contract(
        option_chain,
        right=right,
        today=today,
    )

    if contract is None:
        return {
            "action": "NO_TRADE",
            "reason": f"No {right} contract passed the selection filters",
            "signal": signal,
        }

    budget = (
        account.cash
        if max_trade_budget is None
        else min(account.cash, max_trade_budget)
    )
    quantity = (
        1
        if max_trade_budget is None
        else account.max_affordable_quantity(contract, budget)
    )
    if quantity < 1:
        return {
            "action": "NO_TRADE",
            "reason": "Selected contract exceeds the available trade budget",
            "signal": signal,
        }

    try:
        fill = account.buy_to_open(contract, quantity=quantity)
    except ValueError as exc:
        return {
            "action": "NO_TRADE",
            "reason": str(exc),
            "signal": signal,
        }

    return {
        "action": "PAPER_BUY",
        "right": right,
        "contract": contract.symbol,
        "quantity": quantity,
        "fill": fill,
        "signal": signal,
    }
