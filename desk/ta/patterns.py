"""Causal chart-pattern detectors over a ``features(df)`` frame.

Every function reads only rows at positions <= i (``.iloc``). A pivot at bar j
is used only once confirmed, i.e. j + k <= i. Indicator columns (atr14, vol20,
sma*) that are NaN at bar i make a detector return None/False.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Literal

import pandas as pd


@dataclass(frozen=True)
class Pivot:
    idx: int
    price: float


@dataclass(frozen=True)
class Level:
    price: float
    touches: int
    first_idx: int
    last_idx: int


@dataclass(frozen=True)
class CupHandle:
    rim: float
    cup_low: float
    handle_low: float


def _val(df: pd.DataFrame, col: str, i: int) -> float | None:
    v = float(df[col].iloc[i])
    return None if math.isnan(v) else v


def pivots(df: pd.DataFrame, i: int, k: int = 3, lookback: int = 120) -> tuple[list[Pivot], list[Pivot]]:
    """Return (pivot lows, pivot highs) confirmed at bar i, oldest first.

    A low at j is a pivot if low[j] is strictly lower than the lows of the k
    bars on each side (ties mean not-a-pivot); highs mirror it. Only j with
    j + k <= i and j >= max(k, i - lookback) are considered.
    """
    lows = df["low"].to_numpy()
    highs = df["high"].to_numpy()
    out_l: list[Pivot] = []
    out_h: list[Pivot] = []
    for j in range(max(k, i - lookback), i - k + 1):
        lo, hi = lows[j], highs[j]
        nb = [j + d for d in range(-k, k + 1) if d != 0]
        if all(lo < lows[n] for n in nb):
            out_l.append(Pivot(j, float(lo)))
        if all(hi > highs[n] for n in nb):
            out_h.append(Pivot(j, float(hi)))
    return out_l, out_h


def multi_touch(pivots: list[Pivot], tol_frac: float = 0.015, min_gap: int = 10,
                max_gap: int = 60, touches: int = 2,
                accept: Callable[[Level], bool] | None = None) -> Level | None:
    """Most recent cluster of `touches` pivots at one price that passes every check.

    Consecutive pivots in the cluster are min_gap..max_gap bars apart and all
    prices lie within tol_frac of the cluster mean (max-min <= tol_frac*mean).
    Level price is the mean. "Most recent" = latest last pivot, then latest first.
    `accept` is an extra predicate; candidates failing it are skipped in favour
    of the next most recent cluster.
    """
    ps = sorted(pivots, key=lambda p: p.idx)
    found: list[tuple[tuple[int, int], Level]] = []
    for combo in combinations(ps, touches):
        gaps = [b.idx - a.idx for a, b in zip(combo, combo[1:])]
        if any(g < min_gap or g > max_gap for g in gaps):
            continue
        prices = [p.price for p in combo]
        mean = sum(prices) / len(prices)
        if max(prices) - min(prices) > tol_frac * mean:
            continue
        found.append(((combo[-1].idx, combo[0].idx), Level(mean, touches, combo[0].idx, combo[-1].idx)))
    for _, lvl in sorted(found, key=lambda t: t[0], reverse=True):
        if accept is None or accept(lvl):
            return lvl
    return None


def _unbroken(df: pd.DataFrame, lvl: Level, tol_frac: float, bottom: bool) -> bool:
    """No bar between the first and last touch pierces the level by more than tol_frac."""
    seg = slice(lvl.first_idx, lvl.last_idx + 1)
    if bottom:
        return float(df["low"].iloc[seg].min()) >= lvl.price * (1 - tol_frac)
    return float(df["high"].iloc[seg].max()) <= lvl.price * (1 + tol_frac)


def _reversal(df: pd.DataFrame, i: int, p: dict, touches: int, bottom: bool) -> Level | None:
    atr = _val(df, "atr14", i)
    if atr is None:
        return None
    tol = p.get("tol_frac", 0.015)
    lows, highs = pivots(df, i, k=p.get("k", 3), lookback=p.get("lookback", 120))
    close = float(df["close"].iloc[i])

    def ok(lvl: Level) -> bool:
        if not _unbroken(df, lvl, tol, bottom):
            return False
        seg = slice(lvl.first_idx, lvl.last_idx + 1)
        if bottom:
            return (float(df["high"].iloc[seg].max()) - lvl.price >= p["bounce_atr"] * atr
                    and lvl.price <= close <= lvl.price + p["near_atr"] * atr)
        return (lvl.price - float(df["low"].iloc[seg].min()) >= p["bounce_atr"] * atr
                and lvl.price - p["near_atr"] * atr <= close <= lvl.price)

    return multi_touch(lows if bottom else highs, tol_frac=tol, min_gap=p.get("min_gap", 10),
                       max_gap=p.get("max_gap", 60), touches=touches, accept=ok)


def double_bottom(df: pd.DataFrame, i: int, p: dict) -> Level | None:
    return _reversal(df, i, p, 2, True)


def triple_bottom(df: pd.DataFrame, i: int, p: dict) -> Level | None:
    return _reversal(df, i, p, 3, True)


def double_top(df: pd.DataFrame, i: int, p: dict) -> Level | None:
    return _reversal(df, i, p, 2, False)


def triple_top(df: pd.DataFrame, i: int, p: dict) -> Level | None:
    return _reversal(df, i, p, 3, False)


def trading_range(df: pd.DataFrame, i: int, p: dict) -> tuple[Level, Level] | None:
    """(floor, ceiling): each >= 2 touches (pivots) in the last range_bars bars."""
    atr = _val(df, "atr14", i)
    if atr is None or i < 19:
        return None
    rb = p["range_bars"]
    lows, highs = pivots(df, i, k=p.get("k", 3), lookback=rb)
    tol = p.get("tol_frac", 0.015)
    kw = dict(tol_frac=tol, min_gap=p.get("min_gap", 5), max_gap=rb)
    floor = ceil = None
    for t in (3, 2):
        floor = floor or multi_touch(lows, touches=t, accept=lambda l: _unbroken(df, l, tol, True), **kw)
        ceil = ceil or multi_touch(highs, touches=t, accept=lambda l: _unbroken(df, l, tol, False), **kw)
    if floor is None or ceil is None or ceil.price - floor.price < p["min_height_atr"] * atr:
        return None
    closes = df["close"].iloc[i - 19:i + 1]
    if closes.min() < floor.price - 0.5 * atr or closes.max() > ceil.price + 0.5 * atr:
        return None
    return floor, ceil


def breakout(df: pd.DataFrame, i: int, level: float, direction: Literal["bull", "bear"]) -> bool:
    atr, vol20 = _val(df, "atr14", i), _val(df, "vol20", i)
    if atr is None or vol20 is None or i < 1:
        return False
    if direction not in ("bull", "bear"):
        raise ValueError(f"direction must be 'bull' or 'bear', got {direction!r}")
    sign = 1.0 if direction == "bull" else -1.0
    c, prev = float(df["close"].iloc[i]), float(df["close"].iloc[i - 1])
    return (sign * (c - level) >= 0.25 * atr
            and float(df["volume"].iloc[i]) >= 1.5 * vol20
            and sign * (prev - level) <= 0)


def _wicks(df: pd.DataFrame, i: int) -> tuple[float, float, float]:
    o, h, l, c = (float(df[x].iloc[i]) for x in ("open", "high", "low", "close"))
    body = max(abs(c - o), 0.001 * c)
    return body, min(o, c) - l, h - max(o, c)


def hammer(df: pd.DataFrame, i: int) -> bool:
    if i < 5:
        return False
    body, lower, upper = _wicks(df, i)
    return bool(lower >= 2 * body and upper <= 0.5 * body and df["close"].iloc[i - 5] > df["close"].iloc[i])


def shooting_star(df: pd.DataFrame, i: int) -> bool:
    if i < 5:
        return False
    body, lower, upper = _wicks(df, i)
    return bool(upper >= 2 * body and lower <= 0.5 * body and df["close"].iloc[i - 5] < df["close"].iloc[i])


def cup_handle(df: pd.DataFrame, i: int, p: dict | None = None) -> CupHandle | None:
    """Cup and handle triggered by a bull breakout of the rim on bar i.

    Left rim: max high in [i-150, i-30]. Cup low: min low from the left rim to
    i-1, 12-35% below the left rim. Right rim: max high after the cup low (to
    i-1), within 5% of the left rim. Handle = bars after the right rim up to
    i-1: 5-25 bars, pullback <= 12% from the right rim, handle low above the
    cup midpoint. `p` is accepted for interface symmetry; thresholds are fixed.
    """
    if i < 30:
        return None
    lo_i = max(0, i - 150)
    highs, lows = df["high"], df["low"]
    left_seg = highs.iloc[lo_i:i - 30 + 1]
    left_idx = lo_i + int(left_seg.to_numpy().argmax())
    left = float(left_seg.max())
    cup_seg = lows.iloc[left_idx:i]
    cup_idx = left_idx + int(cup_seg.to_numpy().argmin())
    cup_low = float(cup_seg.min())
    if not 0.12 <= (left - cup_low) / left <= 0.35 or cup_idx >= i - 1:
        return None
    right_seg = highs.iloc[cup_idx + 1:i]
    right_idx = cup_idx + 1 + int(right_seg.to_numpy().argmax())
    right = float(right_seg.max())
    if abs(right - left) / left > 0.05:
        return None
    n_handle = i - right_idx - 1
    if not 5 <= n_handle <= 25:
        return None
    handle_low = float(lows.iloc[right_idx + 1:i].min())
    if (right - handle_low) / right > 0.12 or handle_low <= (left + cup_low) / 2:
        return None
    rim = max(left, right)
    if not breakout(df, i, rim, "bull"):
        return None
    return CupHandle(rim, cup_low, handle_low)


def cross(df: pd.DataFrame, i: int, fast: str = "sma50", slow: str = "sma200") -> Literal["golden", "death"] | None:
    if i < 1:
        return None
    vals = [_val(df, c, j) for j in (i - 1, i) for c in (fast, slow)]
    if any(v is None for v in vals):
        return None
    f0, s0, f1, s1 = vals
    if f0 <= s0 and f1 > s1:
        return "golden"
    if f0 >= s0 and f1 < s1:
        return "death"
    return None
