"""Read-only AAPL market data using Yahoo Finance.

This module retrieves public market data for educational paper simulation.
It never places orders. Yahoo data may be delayed or unavailable.
"""

from datetime import date
import math

import yfinance as yf

from options_paper import OptionQuote


class YahooMarketData:
    def __init__(self, symbol="AAPL"):
        self.symbol = symbol
        self.ticker = yf.Ticker(symbol)

    def get_daily_prices(self):
        """Return daily OHLCV history as a lowercase-column DataFrame."""

        history = self.ticker.history(
            period="2y",
            interval="1d",
            auto_adjust=False,
        )

        if history.empty:
            raise RuntimeError("Yahoo Finance returned no daily price data")

        history = history.rename(
            columns={
                "Open": "open",
                "High": "high",
                "Low": "low",
                "Close": "close",
                "Volume": "volume",
            }
        )

        required = {"high", "low", "close"}
        if not required.issubset(history.columns):
            raise RuntimeError("Daily price data is missing required columns")

        history = history.dropna(subset=["high", "low", "close"])

        if len(history) < 200:
            raise RuntimeError("Yahoo Finance returned fewer than 200 daily bars")

        return history

    def get_option_chain(self, today=None, max_expirations=8):
        """Return usable call and put quotes from upcoming expirations.

        Yahoo does not consistently provide option Greeks. Delta is therefore
        left as 0.0 and must not be interpreted as a measured option delta.
        """

        today = today or date.today()
        quotes = []

        expirations = self.ticker.options
        if not expirations:
            raise RuntimeError("Yahoo Finance returned no option expirations")

        for expiration_text in expirations[:max_expirations]:
            expiration = date.fromisoformat(expiration_text)

            if expiration <= today:
                continue

            chain = self.ticker.option_chain(expiration_text)

            for right, frame in (
                ("call", chain.calls),
                ("put", chain.puts),
            ):
                for row in frame.itertuples(index=False):
                    bid = self._number(getattr(row, "bid", None))
                    ask = self._number(getattr(row, "ask", None))
                    strike = self._number(getattr(row, "strike", None))

                    if bid is None or ask is None or strike is None:
                        continue

                    if bid < 0 or ask <= 0 or ask < bid:
                        continue

                    if not math.isfinite(bid + ask + strike):
                        continue

                    symbol = getattr(row, "contractSymbol", None)
                    if not symbol:
                        continue

                    volume = self._integer(getattr(row, "volume", 0))
                    open_interest = self._integer(
                        getattr(row, "openInterest", 0)
                    )

                    quotes.append(
                        OptionQuote(
                            symbol=str(symbol),
                            right=right,
                            expiration=expiration,
                            strike=strike,
                            bid=bid,
                            ask=ask,
                            delta=0.0,
                            volume=volume,
                            open_interest=open_interest,
                        )
                    )

        if not quotes:
            raise RuntimeError("No usable option quotes were returned")

        return quotes

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None

        if not math.isfinite(number):
            return None

        return number

    @staticmethod
    def _integer(value):
        try:
            if value is None:
                return 0
            return max(0, int(value))
        except (TypeError, ValueError, OverflowError):
            return 0
