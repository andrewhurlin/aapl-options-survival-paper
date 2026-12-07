"""Connect AAPL daily signals to the options paper simulator."""

from aapl_signals import evaluate_signal
from options_paper import OptionsPaperAccount


def run_paper_signal(
    daily_prices,
    option_chain,
    account,
    today,
):
    """Evaluate AAPL and simulate a call entry when a signal qualifies."""

    if not isinstance(account, OptionsPaperAccount):
        raise TypeError("account must be an OptionsPaperAccount")

    signal = evaluate_signal(daily_prices)

    if signal["signal"] != "CALL_CANDIDATE":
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
        right="call",
        today=today,
    )

    if contract is None:
        return {
            "action": "NO_TRADE",
            "reason": "No call contract passed the selection filters",
            "signal": signal,
        }

    try:
        fill = account.buy_to_open(contract, quantity=1)
    except ValueError as exc:
        return {
            "action": "NO_TRADE",
            "reason": str(exc),
            "signal": signal,
        }

    return {
        "action": "PAPER_BUY",
        "right": "call",
        "contract": contract.symbol,
        "fill": fill,
        "signal": signal,
    }
