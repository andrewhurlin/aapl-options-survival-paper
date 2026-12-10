"""Read-only Tradier sandbox market-data adapter."""
from datetime import date, timedelta
import math
import os
import time

import pandas as pd
import requests


class TradierData:
    BASE_URL = "https://sandbox.tradier.com/v1"
    NASDAQ_SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks"

    def __init__(self, token=None, min_request_interval=0.5):
        self.token = token or os.getenv("TRADIER_SANDBOX_TOKEN")
        if not self.token:
            raise ValueError("Set TRADIER_SANDBOX_TOKEN; never put credentials in source code.")
        if (
            isinstance(min_request_interval, bool)
            or not isinstance(min_request_interval, (int, float))
            or not math.isfinite(min_request_interval)
            or min_request_interval < 0
        ):
            raise ValueError("min_request_interval must be a non-negative finite number")
        self.base_url = self.BASE_URL
        self.min_request_interval = min_request_interval
        self._next_request_at = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        })

    def _get(self, path, params=None):
        delay = self._next_request_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._next_request_at = time.monotonic() + self.min_request_interval
        response = self.session.get(self.base_url + path, params=params, timeout=20)
        response.raise_for_status()
        return response.json()

    def expirations(self, symbol):
        return self._get("/markets/options/expirations",
                         {"symbol": symbol, "includeAllRoots": "true", "strikes": "false"})

    def chain(self, symbol, expiration):
        return self._get("/markets/options/chains",
                         {"symbol": symbol, "expiration": expiration, "greeks": "true"})

    def quotes(self, symbols):
        return self._get("/markets/quotes", {"symbols": ",".join(symbols), "greeks": "true"})

    def get_stock_ask(self, symbol):
        """Return a positive current ask for one equity symbol."""
        quote_data = self.quotes([symbol]).get("quotes") or {}
        quote = next(
            (
                item
                for item in self._as_list(quote_data.get("quote"))
                if str(item.get("symbol", "")).upper() == symbol.upper()
            ),
            None,
        )
        ask = self._number(quote.get("ask")) if quote else None
        if ask is None or ask <= 0:
            raise RuntimeError(f"Tradier returned no usable stock ask for {symbol}")
        return ask

    def get_stock_quote(self, symbol):
        """Return a usable current bid and ask for one equity symbol."""
        quote_data = self.quotes([symbol]).get("quotes") or {}
        quote = next(
            (
                item
                for item in self._as_list(quote_data.get("quote"))
                if str(item.get("symbol", "")).upper() == symbol.upper()
            ),
            None,
        )
        bid = self._number(quote.get("bid")) if quote else None
        ask = self._number(quote.get("ask")) if quote else None
        if bid is None or bid < 0 or ask is None or ask <= 0 or ask < bid:
            raise RuntimeError(f"Tradier returned no usable stock quote for {symbol}")
        return {"symbol": symbol.upper(), "bid": bid, "ask": ask}

    def get_top_liquid_nasdaq_symbols(self, limit=150, batch_size=100):
        """Rank Nasdaq-listed symbols by Tradier average volume."""
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit <= 0
            or isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size <= 0
        ):
            raise ValueError("limit and batch_size must be positive integers")

        response = requests.get(
            self.NASDAQ_SCREENER_URL,
            params={
                "tableonly": "true",
                "limit": 6000,
                "exchange": "nasdaq",
            },
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://www.nasdaq.com",
                "Referer": "https://www.nasdaq.com/",
            },
            timeout=30,
        )
        response.raise_for_status()
        table = (
            (response.json().get("data") or {}).get("table") or {}
        )
        rows = table.get("rows")
        if not isinstance(rows, list) or not rows:
            raise RuntimeError("Nasdaq returned no symbols for its stock screener")

        symbols = [
            str(row["symbol"]).upper()
            for row in rows
            if isinstance(row, dict) and row.get("symbol")
        ]
        ranked = {}
        for start in range(0, len(symbols), batch_size):
            payload = self.quotes(symbols[start:start + batch_size])
            quote_data = payload.get("quotes") or {}
            for quote in self._as_list(quote_data.get("quote")):
                symbol = str(quote.get("symbol", "")).upper()
                average_volume = self._number(quote.get("average_volume")) or 0
                current_volume = self._number(quote.get("volume")) or 0
                volume = average_volume if average_volume > 0 else current_volume
                if symbol and volume > 0:
                    ranked[symbol] = max(ranked.get(symbol, 0), volume)

        if not ranked:
            raise RuntimeError("Tradier returned no usable volume quotes for Nasdaq symbols")
        return [
            symbol
            for symbol, _ in sorted(
                ranked.items(),
                key=lambda item: (-item[1], item[0]),
            )[:limit]
        ]

    def get_daily_prices(self, symbol="AAPL", start=None, end=None):
        """Return two years of daily OHLCV bars from Tradier."""
        end = end or date.today()
        start = start or end - timedelta(days=730)
        result = self._get(
            "/markets/history",
            {
                "symbol": symbol,
                "interval": "daily",
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        )
        history = result.get("history") or {}
        rows = self._as_list(history.get("day"))
        if not rows:
            raise RuntimeError("Tradier returned no daily price data")

        frame = pd.DataFrame(rows)
        required = {"date", "high", "low", "close"}
        if not required.issubset(frame.columns):
            raise RuntimeError("Tradier daily price data is missing required fields")

        frame = frame.rename(columns={
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "volume",
        })
        for column in ("open", "high", "low", "close", "volume"):
            if column not in frame:
                frame[column] = float("nan")
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = frame.dropna(subset=["date", "high", "low", "close"])
        frame = frame.set_index("date").sort_index()
        if len(frame) < 150:
            raise RuntimeError(
                f"Tradier returned fewer than 150 daily bars ({len(frame)})"
            )
        return frame

    def get_option_chain(self, symbol="AAPL", today=None, max_expirations=8):
        """Return usable option quotes from upcoming Tradier expirations."""
        from options_paper import OptionQuote

        today = today or date.today()
        expiration_data = self.expirations(symbol).get("expirations") or {}
        expiration_dates = self._as_list(expiration_data.get("date"))
        quotes = []

        for expiration_value in expiration_dates:
            expiration = date.fromisoformat(str(expiration_value)[:10])
            if expiration <= today:
                continue
            if len({quote.expiration for quote in quotes}) >= max_expirations:
                break

            chain_data = self.chain(symbol, expiration.isoformat()).get("options") or {}
            for row in self._as_list(chain_data.get("option")):
                right = str(row.get("option_type", row.get("type", ""))).lower()
                bid = self._number(row.get("bid"))
                ask = self._number(row.get("ask"))
                strike = self._number(row.get("strike"))
                contract_symbol = row.get("symbol")
                if (
                    right not in ("call", "put")
                    or bid is None
                    or ask is None
                    or strike is None
                    or not contract_symbol
                    or bid < 0
                    or ask <= 0
                    or ask < bid
                ):
                    continue

                greeks = row.get("greeks") or {}
                quotes.append(
                    OptionQuote(
                        symbol=str(contract_symbol),
                        right=right,
                        expiration=expiration,
                        strike=strike,
                        bid=bid,
                        ask=ask,
                        delta=self._number(greeks.get("delta")),
                        volume=self._integer(row.get("volume")),
                        open_interest=self._integer(row.get("open_interest")),
                    )
                )

        if not quotes:
            raise RuntimeError("Tradier returned no usable option quotes")
        return quotes

    @staticmethod
    def _as_list(value):
        if value is None:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
        raise RuntimeError("Tradier returned data in an unexpected format")

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _integer(value):
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError, OverflowError):
            return 0
