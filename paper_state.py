
"""Save and restore an educational paper-trading account."""

import json
from datetime import date
from pathlib import Path

from options_paper import OptionQuote, OptionsPaperAccount, Position


def save_account(account, filename="paper_account.json"):
    data = {
        "version": 1,
        "cash": account.cash,
        "fee": account.fee,
        "slippage": account.slippage,
        "realized_pnl": account.realized_pnl,
        "positions": [
            {
                "symbol": p.contract.symbol,
                "right": p.contract.right,
                "expiration": p.contract.expiration.isoformat(),
                "strike": p.contract.strike,
                "bid": p.contract.bid,
                "ask": p.contract.ask,
                "delta": p.contract.delta,
                "volume": p.contract.volume,
                "open_interest": p.contract.open_interest,
                "quantity": p.quantity,
                "entry_price": p.entry_price,
                "entry_cost": p.entry_cost,
            }
            for p in account.positions
        ],
    }

    Path(filename).write_text(
        json.dumps(data, indent=2), encoding="utf-8"
    )


def load_account(filename="paper_account.json"):
    path = Path(filename)

    if not path.exists():
        return OptionsPaperAccount()

    data = json.loads(path.read_text(encoding="utf-8"))

    if data.get("version") != 1:
        raise ValueError("Unsupported paper account file version")

    account = OptionsPaperAccount(
        starting_cash=data["cash"],
        fee_per_contract=data["fee"],
        slippage=data["slippage"],
    )
    account.realized_pnl = float(data["realized_pnl"])

    for item in data["positions"]:
        quote = OptionQuote(
            symbol=item["symbol"],
            right=item["right"],
            expiration=date.fromisoformat(item["expiration"]),
            strike=item["strike"],
            bid=item["bid"],
            ask=item["ask"],
            delta=item["delta"],
            volume=item["volume"],
            open_interest=item["open_interest"],
        )

        account.positions.append(
            Position(
                contract=quote,
                quantity=item["quantity"],
                entry_price=item["entry_price"],
                entry_cost=item["entry_cost"],
            )
        )

    return account
