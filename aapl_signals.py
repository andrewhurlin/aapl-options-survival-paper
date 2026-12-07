
"""Daily AAPL bullish and bearish swing signals for paper research."""

import pandas as pd


def calculate_indicators(df):
    """Calculate RSI(2), SMA(5), SMA(200), and ATR(14)."""
    out = df.copy()

    required = {"high", "low", "close"}
    if not required.issubset(out.columns):
        raise ValueError("Data must contain high, low, and close columns")

    delta = out["close"].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)

    avg_gain = gain.ewm(alpha=0.5, adjust=False).mean()
    avg_loss = loss.ewm(alpha=0.5, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0, float("nan"))
    out["rsi2"] = 100 - (100 / (1 + rs))
    out.loc[avg_loss == 0, "rsi2"] = 100

    out["sma5"] = out["close"].rolling(5).mean()
    out["sma200"] = out["close"].rolling(200).mean()

    previous_close = out["close"].shift(1)

    true_range = pd.concat(
        [
            out["high"] - out["low"],
            (out["high"] - previous_close).abs(),
            (out["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)

    out["atr14"] = true_range.ewm(
        alpha=1 / 14,
        adjust=False
    ).mean()

    return out


def evaluate_signal(
    df,
    rsi_entry_threshold=10,
    rsi_bearish_threshold=90,
):
    """Evaluate the latest daily bar for bullish or bearish setups."""
    if len(df) < 200:
        return {"signal": None, "reason": "Not enough daily history"}

    data = calculate_indicators(df)
    last = data.iloc[-1]

    values = [
        last["rsi2"],
        last["sma5"],
        last["sma200"],
        last["atr14"],
    ]

    if not all(pd.notna(value) for value in values):
        return {"signal": None, "reason": "Indicators unavailable"}

    if last["atr14"] <= 0:
        return {"signal": None, "reason": "Invalid ATR"}

    close = float(last["close"])
    rsi2 = float(last["rsi2"])
    sma5 = float(last["sma5"])
    sma200 = float(last["sma200"])
    atr14 = float(last["atr14"])

    if close > sma200 and close < sma5 and rsi2 < rsi_entry_threshold:
        return {
            "signal": "CALL_CANDIDATE",
            "reason": "Uptrend with an RSI(2) pullback",
            "rsi2": rsi2,
            "atr14": atr14,
        }

    if close < sma200 and close > sma5 and rsi2 > rsi_bearish_threshold:
        return {
            "signal": "PUT_CANDIDATE",
            "reason": "Downtrend with an RSI(2) rebound",
            "rsi2": rsi2,
            "atr14": atr14,
        }

    return {
        "signal": None,
        "reason": "No bullish or bearish swing setup",
        "rsi2": rsi2,
        "atr14": atr14,
    }
