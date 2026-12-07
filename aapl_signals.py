"""Daily AAPL swing signals for educational paper-trading research."""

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


def evaluate_signal(df, rsi_entry_threshold=10):
    """Evaluate the latest completed daily bar."""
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

    if last["close"] > last["sma200"]:
        if last["close"] < last["sma5"]:
            if last["rsi2"] < rsi_entry_threshold:
                return {
                    "signal": "CALL_CANDIDATE",
                    "reason": "Uptrend with an RSI(2) pullback",
                    "rsi2": float(last["rsi2"]),
                    "atr14": float(last["atr14"]),
                }

    return {
        "signal": None,
        "reason": "No bullish swing setup",
        "rsi2": float(last["rsi2"]),
        "atr14": float(last["atr14"]),
  }
