from datetime import date, timedelta

from tradier_options_data import TradierData


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payloads):
        self.headers = {}
        self.payloads = payloads
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, params, timeout))
        return FakeResponse(self.payloads[url.rsplit("/", 1)[-1]])


def test_daily_history_uses_tradier_and_returns_sorted_ohlcv():
    today = date(2026, 12, 7)
    days = [
        {
            "date": (today - timedelta(days=offset)).isoformat(),
            "open": 100 + offset,
            "high": 102 + offset,
            "low": 99 + offset,
            "close": 101 + offset,
            "volume": 1000,
        }
        for offset in range(220)
    ]
    session = FakeSession({"history": {"history": {"day": days}}})
    market = TradierData(token="sandbox-token")
    market.session = session

    prices = market.get_daily_prices("AAPL", end=today)

    url, params, timeout = session.calls[0]
    assert url == "https://sandbox.tradier.com/v1/markets/history"
    assert params == {
        "symbol": "AAPL",
        "interval": "daily",
        "start": (today - timedelta(days=730)).isoformat(),
        "end": today.isoformat(),
    }
    assert timeout == 20
    assert len(prices) == 220
    assert prices.index.is_monotonic_increasing
    assert {"open", "high", "low", "close", "volume"} <= set(prices.columns)


def test_option_chain_maps_tradier_response_to_simulator_quotes():
    today = date(2026, 12, 7)
    expiration = today + timedelta(days=21)
    session = FakeSession({
        "expirations": {
            "expirations": {"date": [(today - timedelta(days=1)).isoformat(),
                                     expiration.isoformat()]}
        },
        "chains": {
            "options": {
                "option": {
                    "symbol": "AAPL270115C00250000",
                    "option_type": "call",
                    "expiration_date": expiration.isoformat(),
                    "strike": 250,
                    "bid": 2.4,
                    "ask": 2.5,
                    "volume": 10,
                    "open_interest": 20,
                    "greeks": {"delta": 0.4},
                }
            }
        },
    })
    market = TradierData(token="sandbox-token")
    market.session = session

    quotes = market.get_option_chain("AAPL", today=today)

    assert len(quotes) == 1
    quote = quotes[0]
    assert quote.symbol == "AAPL270115C00250000"
    assert quote.right == "call"
    assert quote.expiration == expiration
    assert (quote.bid, quote.ask, quote.delta) == (2.4, 2.5, 0.4)
    assert (quote.volume, quote.open_interest) == (10, 20)
    assert all(call[0].startswith(TradierData.BASE_URL) for call in session.calls)


def test_get_stock_ask_returns_quote_for_requested_symbol():
    session = FakeSession({
        "quotes": {
            "quotes": {
                "quote": [
                    {"symbol": "OTHER", "ask": 12.5},
                    {"symbol": "AAPL", "ask": "250.25"},
                ]
            }
        }
    })
    market = TradierData(token="sandbox-token")
    market.session = session

    assert market.get_stock_ask("AAPL") == 250.25
    assert session.calls[0][1] == {
        "symbols": "AAPL",
        "greeks": "true",
    }


def test_get_stock_quote_returns_bid_and_ask_for_requested_symbol():
    session = FakeSession({
        "quotes": {
            "quotes": {
                "quote": [
                    {"symbol": "OTHER", "bid": 12.0, "ask": 12.5},
                    {"symbol": "AAPL", "bid": "250.00", "ask": "250.25"},
                ]
            }
        }
    })
    market = TradierData(token="sandbox-token")
    market.session = session

    assert market.get_stock_quote("AAPL") == {
        "symbol": "AAPL",
        "bid": 250.0,
        "ask": 250.25,
    }


def test_top_liquid_symbols_are_ranked_by_average_volume(monkeypatch):
    class ScreenerResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "data": {
                    "table": {
                        "rows": [
                            {"symbol": "AAA"},
                            {"symbol": "BBB"},
                            {"symbol": "CCC"},
                        ]
                    }
                }
            }

    monkeypatch.setattr(
        "tradier_options_data.requests.get",
        lambda *args, **kwargs: ScreenerResponse(),
    )
    market = TradierData(token="sandbox-token")
    market.quotes = lambda symbols: {
        "quotes": {
            "quote": [
                {"symbol": "AAA", "average_volume": 100, "volume": 900},
                {"symbol": "BBB", "average_volume": 300, "volume": 100},
                {"symbol": "CCC", "average_volume": 200, "volume": 50},
            ]
        }
    }

    assert market.get_top_liquid_nasdaq_symbols(limit=2, batch_size=3) == [
        "BBB",
        "CCC",
    ]
