"""Pure, causal technical indicators. Series in, Series out, NaN during warm-up.

Every value at bar i depends only on bars <= i.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return _wilder(tr, n)


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    delta = s.diff()
    gain = _wilder(delta.clip(lower=0.0), n)
    loss = _wilder((-delta).clip(lower=0.0), n)
    out = 100.0 - 100.0 / (1.0 + gain / loss.where(loss != 0))
    out = out.where(~((loss == 0) & (gain > 0)), 100.0)
    out = out.where(~((loss == 0) & (gain == 0)), 50.0)
    return out.where(gain.notna() & loss.notna())


def macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(s, fast) - ema(s, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def reverse_macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    """Next-bar close at which MACD equals its signal line (hist == 0)."""
    af, aw = 2.0 / (fast + 1), 2.0 / (slow + 1)
    ef = s.ewm(span=fast, adjust=False).mean()
    es = s.ewm(span=slow, adjust=False).mean()
    sig = macd(s, fast, slow, signal)["signal"]
    p = (sig - (1 - af) * ef + (1 - aw) * es) / (af - aw)
    return p.where(sig.notna())


def bollinger(s: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(s, n)
    sd = s.rolling(n, min_periods=n).std(ddof=0)
    return pd.DataFrame({"mid": mid, "upper": mid + k * sd, "lower": mid - k * sd})


def heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    ha_c = (o + h + l + c) / 4.0
    ha_o = np.empty_like(ha_c)
    if len(ha_o):
        ha_o[0] = (o[0] + c[0]) / 2.0
    for i in range(1, len(ha_o)):
        ha_o[i] = (ha_o[i - 1] + ha_c[i - 1]) / 2.0
    return pd.DataFrame(
        {
            "ha_open": ha_o,
            "ha_high": np.maximum.reduce([h, ha_o, ha_c]),
            "ha_low": np.minimum.reduce([l, ha_o, ha_c]),
            "ha_close": ha_c,
        },
        index=df.index,
    )


def features(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    c = df["close"]
    out["sma20"] = sma(c, 20)
    out["sma50"] = sma(c, 50)
    out["sma200"] = sma(c, 200)
    out["atr14"] = atr(df, 14)
    out["rsi14"] = rsi(c, 14)
    m = macd(c)
    out["macd"], out["macd_signal"], out["macd_hist"] = m["macd"], m["signal"], m["hist"]
    out["rmacd"] = reverse_macd(c)
    b = bollinger(c)
    out["bb_mid"], out["bb_upper"], out["bb_lower"] = b["mid"], b["upper"], b["lower"]
    ha = heikin_ashi(df)
    out["ha_open"], out["ha_close"] = ha["ha_open"], ha["ha_close"]
    out["vol20"] = sma(df["volume"], 20)
    return out
