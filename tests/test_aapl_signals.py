import pandas as pd

from aapl_signals import calculate_indicators, evaluate_signal


def make_prices(n=210):
    close = [100.0 + i * 0.5 for i in range(n)]
    close[-2] = close[-3] - 2.0
    close[-1] = close[-2] - 2.0

    return pd.DataFrame({
        "high": [x + 1 for x in close],
        "low": [x - 1 for x in close],
        "close": close,
    })


def test_insufficient_history():
    df = make_prices(149)
    result = evaluate_signal(df)
    assert result["signal"] is None
    assert result["reason"] == "Not enough daily history"


def test_indicators_are_calculated():
    result = calculate_indicators(make_prices())
    for column in ["rsi2", "sma5", "sma200", "atr14"]:
        assert column in result.columns


def test_sma200_is_unavailable_with_150_bars():
    result = evaluate_signal(make_prices(150))

    assert result["signal"] is None
    assert result["reason"] == "Indicators unavailable"


def test_bullish_pullback_signal():
    result = evaluate_signal(make_prices())
    assert result["signal"] == "CALL_CANDIDATE"


def test_no_signal_for_steady_uptrend():
    df = make_prices()
    df["close"] = [100.0 + i * 0.5 for i in range(len(df))]
    df["high"] = df["close"] + 1
    df["low"] = df["close"] - 1

    result = evaluate_signal(df)
    assert result["signal"] is None
