"""Confirmation filters: (features frame, i, direction) -> bool. NaN inputs fail."""
from __future__ import annotations

import math
from typing import Callable

import pandas as pd


def _v(df: pd.DataFrame, col: str, i: int) -> float:
    return float(df[col].iloc[i])


def _cmp(df: pd.DataFrame, i: int, direction: str, a: str, b: str) -> bool:
    """bull: a >= b; bear: a <= b (NaN -> False); neutral: True."""
    if direction == "neutral":
        return True
    x, y = _v(df, a, i), _v(df, b, i)
    if math.isnan(x) or math.isnan(y):
        return False
    return x >= y if direction == "bull" else x <= y


def trend(df: pd.DataFrame, i: int, direction: str) -> bool:
    if direction == "neutral":
        return True
    f, s = _v(df, "sma50", i), _v(df, "sma200", i)
    if math.isnan(f) or math.isnan(s):
        return False
    return f > s if direction == "bull" else f < s


def macd(df: pd.DataFrame, i: int, direction: str) -> bool:
    if direction == "neutral":
        return True
    m, s = _v(df, "macd", i), _v(df, "macd_signal", i)
    if math.isnan(m) or math.isnan(s):
        return False
    return m > s if direction == "bull" else m < s


def rmacd(df: pd.DataFrame, i: int, direction: str) -> bool:
    return _cmp(df, i, direction, "close", "rmacd")


def rsi(df: pd.DataFrame, i: int, direction: str) -> bool:
    if direction == "neutral":
        return True
    r = _v(df, "rsi14", i)
    if math.isnan(r):
        return False
    return r <= 60 if direction == "bull" else r >= 40


def heikin_ashi(df: pd.DataFrame, i: int, direction: str) -> bool:
    if direction == "neutral":
        return True
    if i < 1:
        return False
    for j in (i - 1, i):
        o, c = _v(df, "ha_open", j), _v(df, "ha_close", j)
        if math.isnan(o) or math.isnan(c):
            return False
        if (c <= o) if direction == "bull" else (c >= o):
            return False
    return True


def bb_inside(df: pd.DataFrame, i: int, direction: str) -> bool:
    if direction != "neutral":
        return True
    lo, hi, c = _v(df, "bb_lower", i), _v(df, "bb_upper", i), _v(df, "close", i)
    if math.isnan(lo) or math.isnan(hi):
        return False
    return lo <= c <= hi


FILTERS: dict[str, Callable[[pd.DataFrame, int, str], bool]] = {
    "trend": trend,
    "macd": macd,
    "rmacd": rmacd,
    "rsi": rsi,
    "heikin_ashi": heikin_ashi,
    "bb_inside": bb_inside,
}

FILTER_SETS: list[tuple[str, ...]] = [
    (), ("trend",), ("macd",), ("rmacd",), ("rsi",), ("heikin_ashi",), ("trend", "macd"),
]
