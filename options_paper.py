"""Educational midpoint-fill options simulator. Never sends broker orders."""

from dataclasses import dataclass
from datetime import date
import math
from typing import Optional


@dataclass
class OptionQuote:
    symbol: str
    right: str
    expiration: date
    strike: float
    bid: float
    ask: float
    delta: Optional[float] = None
    volume: int = 0
    open_interest: int = 0


@dataclass
class Position:
    contract: OptionQuote
    quantity: int
    entry_price: float
    entry_cost: float


class OptionsPaperAccount:
    def __init__(
        self,
        starting_cash=1000.0,
        fee_per_contract=0.65,
        slippage=0.01,
    ):
        if starting_cash <= 0 or fee_per_contract < 0 or slippage < 0:
            raise ValueError("Invalid account settings")

        self.cash = float(starting_cash)
        self.fee = float(fee_per_contract)
        self.slippage = float(slippage)
        self.positions = []
        self.realized_pnl = 0.0

    @staticmethod
    def _midpoint(quote):
        if quote.bid < 0 or quote.ask <= 0 or quote.ask < quote.bid:
            raise ValueError("Invalid quote")
        return (quote.bid + quote.ask) / 2

    def choose_contract(
        self,
        chain,
        right,
        today,
        min_dte=7,
        max_dte=45,
        min_abs_delta=0.20,
        max_abs_delta=0.65,
        max_spread_pct=0.25,
        min_volume=1,
        min_open_interest=1,
    ):
        right = right.lower()

        if right not in ("call", "put"):
            raise ValueError("right must be 'call' or 'put'")

        candidates = []

        for q in chain:
            dte = (q.expiration - today).days
            mid = (
                (q.bid + q.ask) / 2
                if q.bid >= 0 and q.ask >= 0
                else 0
            )
            spread_pct = (
                (q.ask - q.bid) / mid
                if mid > 0
                else float("inf")
            )

            delta_known = q.delta is not None

            if delta_known:
                delta_ok = (
                    min_abs_delta <= abs(q.delta) <= max_abs_delta
                )
                delta_distance = abs(abs(q.delta) - 0.40)
            else:
                # Unknown delta is allowed, but is never treated as measured.
                delta_ok = True
                delta_distance = 0.0

            if (
                q.right.lower() == right
                and min_dte <= dte <= max_dte
                and delta_ok
                and q.bid >= 0
                and q.ask > 0
                and q.ask >= q.bid
                and spread_pct <= max_spread_pct
                and q.volume >= min_volume
                and q.open_interest >= min_open_interest
            ):
                candidates.append(
                    (
                        spread_pct,
                        -q.volume,
                        delta_distance,
                        q,
                    )
                )

        return min(
            candidates,
            default=(None, None, None, None),
            key=lambda x: x[:3],
        )[3]

    def buy_to_open(self, quote, quantity=1):
        if (
            quantity <= 0
            or quote.ask <= 0
            or quote.bid < 0
            or quote.ask < quote.bid
        ):
            raise ValueError("Invalid quantity or quote")

        fill = self._midpoint(quote) + self.slippage
        cost = fill * 100 * quantity + self.fee * quantity

        if cost > self.cash:
            raise ValueError("Insufficient simulated cash")

        self.cash -= cost
        self.positions.append(
            Position(quote, quantity, fill, cost)
        )

        return fill

    def max_affordable_quantity(self, quote, budget):
        """Size against the ask so a repriced buy remains within its budget."""
        if (
            isinstance(budget, bool)
            or not isinstance(budget, (int, float))
            or not math.isfinite(budget)
            or budget <= 0
        ):
            raise ValueError("budget must be a positive finite number")
        if (
            quote.ask <= 0
            or quote.bid < 0
            or quote.ask < quote.bid
        ):
            raise ValueError("Invalid quote")

        per_contract_cost = (quote.ask + self.slippage) * 100 + self.fee
        return math.floor(budget / per_contract_cost)

    def sell_to_close(self, index=0):
        pos = self.positions.pop(index)

        fill = max(0.0, self._midpoint(pos.contract) - self.slippage)
        proceeds = (
            fill * 100 * pos.quantity
            - self.fee * pos.quantity
        )
        pnl = proceeds - pos.entry_cost

        self.cash += proceeds
        self.realized_pnl += pnl

        return {
            "fill": fill,
            "pnl": pnl,
            "cash": self.cash,
        }

    def update_quote(self, symbol, new_quote):
        """Update the market quote for an existing paper position."""

        if new_quote.symbol != symbol:
            raise ValueError(
                "Quote symbol does not match requested symbol"
            )

        for position in self.positions:
            if position.contract.symbol == symbol:
                if new_quote.right != position.contract.right:
                    raise ValueError("Option right cannot change")

                if new_quote.expiration != position.contract.expiration:
                    raise ValueError("Expiration cannot change")

                if new_quote.strike != position.contract.strike:
                    raise ValueError("Strike cannot change")

                if (
                    new_quote.bid < 0
                    or new_quote.ask <= 0
                    or new_quote.ask < new_quote.bid
                ):
                    raise ValueError("Invalid quote")

                position.contract = new_quote
                return 1

        return 0

    def unrealized_pnl(self):
        """Estimate open-position P&L after entry and exit fees."""

        total = 0.0

        for position in self.positions:
            exit_value = max(
                0.0,
                self._midpoint(position.contract) - self.slippage,
            )

            estimated_proceeds = (
                exit_value * 100 * position.quantity
                - self.fee * position.quantity
            )

            total += estimated_proceeds - position.entry_cost

        return total
