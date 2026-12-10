"""Explicit sandbox-only Tradier order client."""

import os
import math

import requests


class TradierSandbox:
    BASE_URL = "https://sandbox.tradier.com/v1"
    ALLOWED_SIDES = {"buy_to_open", "sell_to_close"}
    ALLOWED_EQUITY_SIDES = {"buy", "sell"}
    ALLOWED_DURATIONS = {"day", "gtc"}

    def __init__(self, token=None, account_id=None, session=None):
        self.token = token or os.getenv("TRADIER_SANDBOX_TOKEN")
        self.account_id = account_id or os.getenv("TRADIER_SANDBOX_ACCOUNT_ID")
        if not self.token:
            raise ValueError(
                "Set TRADIER_SANDBOX_TOKEN; never put credentials in source code."
            )
        if not self.account_id:
            raise ValueError("Set TRADIER_SANDBOX_ACCOUNT_ID.")

        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        })

    def preview_option_limit_order(
        self, symbol, option_symbol, side, quantity, limit_price, duration="day"
    ):
        return self._option_limit_order(
            symbol, option_symbol, side, quantity, limit_price, duration,
            preview=True,
        )

    def submit_option_limit_order(
        self, symbol, option_symbol, side, quantity, limit_price, duration="day"
    ):
        """Submit a simulated order to the Tradier sandbox, never production."""
        return self._option_limit_order(
            symbol, option_symbol, side, quantity, limit_price, duration,
            preview=False,
        )

    def submit_equity_limit_order(
        self, symbol, quantity, limit_price, duration="gtc", side="buy"
    ):
        """Submit a sandbox stock limit buy or long-position sale."""
        if not symbol:
            raise ValueError("symbol is required.")
        if side not in self.ALLOWED_EQUITY_SIDES:
            raise ValueError("side must be 'buy' or 'sell'.")
        if duration not in self.ALLOWED_DURATIONS:
            raise ValueError("duration must be 'day' or 'gtc'.")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("quantity must be a positive integer.")
        if (
            isinstance(limit_price, bool)
            or not isinstance(limit_price, (int, float))
            or not math.isfinite(limit_price)
            or limit_price <= 0
        ):
            raise ValueError("limit_price must be a positive finite number.")

        payload = {
            "class": "equity",
            "symbol": symbol.upper(),
            "side": side,
            "quantity": quantity,
            "type": "limit",
            "duration": duration,
            "price": str(limit_price),
            "preview": "false",
        }
        response = self.session.post(
            f"{self.BASE_URL}/accounts/{self.account_id}/orders",
            data=payload,
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    def get_account_orders(self):
        return self._get_account_collection("orders", "order")

    def get_account_positions(self):
        return self._get_account_collection("positions", "position")

    def modify_order(self, order_id, limit_price, duration=None):
        """Change an open limit order's price without changing its quantity."""
        if (
            isinstance(order_id, bool)
            or not (
                isinstance(order_id, int)
                and order_id > 0
                or isinstance(order_id, str)
                and order_id.isdigit()
                and int(order_id) > 0
            )
        ):
            raise ValueError("order_id must be a positive integer.")
        if (
            isinstance(limit_price, bool)
            or not isinstance(limit_price, (int, float))
            or not math.isfinite(limit_price)
            or limit_price <= 0
        ):
            raise ValueError("limit_price must be a positive finite number.")
        if duration is not None and duration not in self.ALLOWED_DURATIONS:
            raise ValueError("duration must be 'day' or 'gtc'.")

        payload = {
            "order_id": order_id,
            "price": str(limit_price),
        }
        if duration is not None:
            payload["duration"] = duration
        response = self.session.put(
            f"{self.BASE_URL}/accounts/{self.account_id}/orders/{order_id}",
            data=payload,
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    def cancel_order(self, order_id):
        """Request cancellation of an existing sandbox order."""
        if (
            isinstance(order_id, bool)
            or not (
                isinstance(order_id, int)
                and order_id > 0
                or isinstance(order_id, str)
                and order_id.isdigit()
                and int(order_id) > 0
            )
        ):
            raise ValueError("order_id must be a positive integer.")
        response = self.session.delete(
            f"{self.BASE_URL}/accounts/{self.account_id}/orders/{order_id}",
            timeout=20,
        )
        response.raise_for_status()
        return response.json()

    def _get_account_collection(self, collection, item):
        response = self.session.get(
            f"{self.BASE_URL}/accounts/{self.account_id}/{collection}",
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        contents = payload.get(collection) or {}
        values = contents.get(item) if isinstance(contents, dict) else contents
        if values is None or values == {} or values == "":
            return []
        if isinstance(values, dict):
            return [values]
        if isinstance(values, list):
            return values
        raise RuntimeError(f"Tradier returned unexpected {collection} data")

    def _option_limit_order(
        self, symbol, option_symbol, side, quantity, limit_price, duration,
        preview,
    ):
        if not symbol or not option_symbol:
            raise ValueError("symbol and option_symbol are required.")
        if side not in self.ALLOWED_SIDES:
            raise ValueError(
                "side must be 'buy_to_open' or 'sell_to_close'."
            )
        if duration not in self.ALLOWED_DURATIONS:
            raise ValueError("duration must be 'day' or 'gtc'.")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            raise ValueError("quantity must be a positive integer.")
        if (
            isinstance(limit_price, bool)
            or not isinstance(limit_price, (int, float))
            or not math.isfinite(limit_price)
            or limit_price <= 0
        ):
            raise ValueError("limit_price must be a positive finite number.")

        payload = {
            "class": "option",
            "symbol": symbol.upper(),
            "option_symbol": option_symbol,
            "side": side,
            "quantity": quantity,
            "type": "limit",
            "duration": duration,
            "price": str(limit_price),
            "preview": str(preview).lower(),
        }
        response = self.session.post(
            f"{self.BASE_URL}/accounts/{self.account_id}/orders",
            data=payload,
            timeout=20,
        )
        response.raise_for_status()
        return response.json()
