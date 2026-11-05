"""Setup registry: wraps the Task 3 detectors into Signals."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import pandas as pd

from desk.setups.signal import Signal
from desk.ta import patterns as pt

Detect = Callable[[pd.DataFrame, int, str, dict], Signal | None]

CREDIT_DTE, DEBIT_DTE = 38, 30
_BUFFER = [0, 0.5]


@dataclass(frozen=True)
class SetupSpec:
    name: str
    detect: Detect
    grid: dict[str, list]


def _f(df: pd.DataFrame, col: str, i: int) -> float | None:
    v = float(df[col].iloc[i])
    return None if math.isnan(v) else v


def _sig(df, i, ticker, setup, direction, structure, atr, note, **kw) -> Signal:
    fields = dict(floor=None, ceiling=None, invalid_below=None, invalid_above=None, target=None)
    fields.update(kw)
    return Signal(ticker=ticker, day=df.index[i].date(), setup=setup, direction=direction,
                  structure=structure, atr=atr, note=note, **fields)


def _px(x: float) -> str:
    return f"${x:,.2f}"


def _all_levels(df: pd.DataFrame, pivs: list[pt.Pivot], bottom: bool, keep: Callable[[pt.Level], bool]) -> list[pt.Level]:
    """Every >=2-touch, unbroken level from `pivs` passing `keep`."""
    out: list[pt.Level] = []

    def accept(lvl: pt.Level) -> bool:
        if pt._unbroken(df, lvl, 0.015, bottom) and keep(lvl):
            out.append(lvl)
        return False

    pt.multi_touch(pivs, touches=2, accept=accept)
    return out


# --- reversal patterns -------------------------------------------------------------
def _reversal_detector(name: str, fn, bull: bool, touches_word: str) -> Detect:
    def detect(df, i, ticker, p):
        atr = _f(df, "atr14", i)
        if atr is None:
            return None
        lvl = fn(df, i, p)
        if lvl is None:
            return None
        if bull:
            return _sig(df, i, ticker, name, "bull", "put_credit", atr,
                        f"{ticker} bounced off {_px(lvl.price)} support {touches_word}; selling puts below it.",
                        floor=lvl.price, invalid_below=lvl.price - 0.5 * atr)
        return _sig(df, i, ticker, name, "bear", "call_credit", atr,
                    f"{ticker} was rejected at {_px(lvl.price)} resistance {touches_word}; selling calls above it.",
                    ceiling=lvl.price, invalid_above=lvl.price + 0.5 * atr)
    return detect


# --- ranges -----------------------------------------------------------------------------
def _range_condor(df, i, ticker, p):
    atr = _f(df, "atr14", i)
    r = pt.trading_range(df, i, p)
    if atr is None or r is None:
        return None
    fl, ce = r
    return _sig(df, i, ticker, "range_condor", "neutral", "iron_condor", atr,
                f"{ticker} is stuck between {_px(fl.price)} and {_px(ce.price)}; selling an iron condor around that range.",
                floor=fl.price, ceiling=ce.price,
                invalid_below=fl.price - 0.5 * atr, invalid_above=ce.price + 0.5 * atr)


def _range_floor(df, i, ticker, p):
    atr = _f(df, "atr14", i)
    r = pt.trading_range(df, i, p)
    if atr is None or r is None:
        return None
    fl, ce = r
    if float(df["close"].iloc[i]) > fl.price + (ce.price - fl.price) / 3:
        return None
    return _sig(df, i, ticker, "range_floor", "bull", "put_credit", atr,
                f"{ticker} is near the bottom of its {_px(fl.price)}-{_px(ce.price)} range; selling puts below the floor.",
                floor=fl.price, invalid_below=fl.price - 0.5 * atr)


def _range_ceiling(df, i, ticker, p):
    atr = _f(df, "atr14", i)
    r = pt.trading_range(df, i, p)
    if atr is None or r is None:
        return None
    fl, ce = r
    if float(df["close"].iloc[i]) < ce.price - (ce.price - fl.price) / 3:
        return None
    return _sig(df, i, ticker, "range_ceiling", "bear", "call_credit", atr,
                f"{ticker} is near the top of its {_px(fl.price)}-{_px(ce.price)} range; selling calls above the ceiling.",
                ceiling=ce.price, invalid_above=ce.price + 0.5 * atr)


# --- breakouts ----------------------------------------------------------------------------
def _breakout_levels(df, i, p, bull: bool) -> list[tuple[float, float | None]]:
    """(level, range_height or None), evaluated on bar i-1 so bar i cannot destroy the structure."""
    out: list[tuple[float, float | None]] = []
    if i < 1:
        return out
    r = pt.trading_range(df, i - 1, p)
    if r is not None:
        fl, ce = r
        out.append(((ce.price if bull else fl.price), ce.price - fl.price))
    for fn in ((pt.triple_top, pt.double_top) if bull else (pt.triple_bottom, pt.double_bottom)):
        lvl = fn(df, i - 1, p)
        if lvl is not None:
            out.append((lvl.price, None))
    return out


def _breakout_detector(name: str, bull: bool) -> Detect:
    def detect(df, i, ticker, p):
        atr = _f(df, "atr14", i)
        if atr is None:
            return None
        for level, height in _breakout_levels(df, i, p, bull):
            if not pt.breakout(df, i, level, "bull" if bull else "bear"):
                continue
            move = height if height is not None else 3 * atr
            if bull:
                return _sig(df, i, ticker, name, "bull", "call_debit", atr,
                            f"{ticker} broke out above {_px(level)} on heavy volume; buying a call spread.",
                            floor=level, target=level + move, invalid_below=level - 0.25 * atr)
            return _sig(df, i, ticker, name, "bear", "put_debit", atr,
                        f"{ticker} broke down below {_px(level)} on heavy volume; buying a put spread.",
                        ceiling=level, target=level - move, invalid_above=level + 0.25 * atr)
        return None
    return detect


def _cup_handle(df, i, ticker, p):
    atr = _f(df, "atr14", i)
    ch = pt.cup_handle(df, i, p)
    if atr is None or ch is None:
        return None
    return _sig(df, i, ticker, "cup_handle", "bull", "call_debit", atr,
                f"{ticker} broke out of a cup and handle above {_px(ch.rim)}; buying a call spread.",
                target=ch.rim + (ch.rim - ch.cup_low), invalid_below=ch.handle_low)


# --- candles at levels ----------------------------------------------------------------------------
def _candle_detector(name: str, bull: bool) -> Detect:
    def detect(df, i, ticker, p):
        atr = _f(df, "atr14", i)
        if atr is None or not (pt.hammer(df, i) if bull else pt.shooting_star(df, i)):
            return None
        lows, highs = pt.pivots(df, i)
        probe = float(df["low"].iloc[i]) if bull else float(df["high"].iloc[i])
        lvl = pt.multi_touch(
            lows if bull else highs, touches=2,
            accept=lambda l: pt._unbroken(df, l, 0.015, bull) and abs(probe - l.price) <= 0.5 * atr)
        if lvl is None:
            return None
        if bull:
            return _sig(df, i, ticker, name, "bull", "put_credit", atr,
                        f"{ticker} printed a hammer on {_px(lvl.price)} support; selling puts below it.",
                        floor=lvl.price, invalid_below=lvl.price - 0.5 * atr)
        return _sig(df, i, ticker, name, "bear", "call_credit", atr,
                    f"{ticker} printed a shooting star at {_px(lvl.price)} resistance; selling calls above it.",
                    ceiling=lvl.price, invalid_above=lvl.price + 0.5 * atr)
    return detect


# --- Bollinger -----------------------------------------------------------------------------------
def _bb_detector(name: str, bull: bool) -> Detect:
    def detect(df, i, ticker, p):
        atr, mid = _f(df, "atr14", i), _f(df, "bb_mid", i)
        band = _f(df, "bb_lower" if bull else "bb_upper", i)
        if atr is None or mid is None or band is None:
            return None
        close = float(df["close"].iloc[i])
        if bull:
            if close > band:
                return None
            fl = min(float(df["low"].iloc[i]), band)
            return _sig(df, i, ticker, name, "bull", "put_credit", atr,
                        f"{ticker} closed below its lower Bollinger band; selling puts below {_px(fl)}.",
                        floor=fl, target=mid, invalid_below=fl - 0.5 * atr)
        if close < band:
            return None
        ce = max(float(df["high"].iloc[i]), band)
        return _sig(df, i, ticker, name, "bear", "call_credit", atr,
                    f"{ticker} closed above its upper Bollinger band; selling calls above {_px(ce)}.",
                    ceiling=ce, target=mid, invalid_above=ce + 0.5 * atr)
    return detect


# --- crosses -------------------------------------------------------------------------------------
def _cross_detector(name: str, bull: bool) -> Detect:
    def detect(df, i, ticker, p):
        atr = _f(df, "atr14", i)
        if atr is None or pt.cross(df, i) != ("golden" if bull else "death"):
            return None
        close = float(df["close"].iloc[i])
        lows, highs = pt.pivots(df, i)
        if bull:
            lv = _all_levels(df, lows, True, lambda l: l.price < close)
            if not lv:
                return None
            lvl = max(lv, key=lambda l: l.price)
            return _sig(df, i, ticker, name, "bull", "put_credit", atr,
                        f"{ticker} just had a golden cross with support at {_px(lvl.price)}; selling puts below it.",
                        floor=lvl.price, invalid_below=lvl.price - 0.5 * atr)
        lv = _all_levels(df, highs, False, lambda l: l.price > close)
        if not lv:
            return None
        lvl = min(lv, key=lambda l: l.price)
        return _sig(df, i, ticker, name, "bear", "call_credit", atr,
                    f"{ticker} just had a death cross with resistance at {_px(lvl.price)}; selling calls above it.",
                    ceiling=lvl.price, invalid_above=lvl.price + 0.5 * atr)
    return detect


def _grid(structure_dte: int, **fixed_or_tuned) -> dict[str, list]:
    g = {k: (v if isinstance(v, list) else [v]) for k, v in fixed_or_tuned.items()}
    g["buffer_atr"] = list(_BUFFER)
    g["dte"] = [structure_dte]
    return g


_MT = dict(near_atr=[0.5, 1.5], bounce_atr=3)
_RANGE = dict(range_bars=[40, 60], min_height_atr=4)
# breakouts: the range / top structure used for the level is a single fixed point
_BRK = dict(range_bars=60, min_height_atr=4, near_atr=1.5, bounce_atr=3)

_SPECS = [
    SetupSpec("double_bottom", _reversal_detector("double_bottom", pt.double_bottom, True, "twice"), _grid(CREDIT_DTE, **_MT)),
    SetupSpec("triple_bottom", _reversal_detector("triple_bottom", pt.triple_bottom, True, "three times"), _grid(CREDIT_DTE, **_MT)),
    SetupSpec("double_top", _reversal_detector("double_top", pt.double_top, False, "twice"), _grid(CREDIT_DTE, **_MT)),
    SetupSpec("triple_top", _reversal_detector("triple_top", pt.triple_top, False, "three times"), _grid(CREDIT_DTE, **_MT)),
    SetupSpec("range_condor", _range_condor, _grid(CREDIT_DTE, **_RANGE)),
    SetupSpec("range_floor", _range_floor, _grid(CREDIT_DTE, **_RANGE)),
    SetupSpec("range_ceiling", _range_ceiling, _grid(CREDIT_DTE, **_RANGE)),
    SetupSpec("breakout_up", _breakout_detector("breakout_up", True), _grid(DEBIT_DTE, **_BRK)),
    SetupSpec("breakdown", _breakout_detector("breakdown", False), _grid(DEBIT_DTE, **_BRK)),
    SetupSpec("cup_handle", _cup_handle, _grid(DEBIT_DTE)),
    SetupSpec("hammer_support", _candle_detector("hammer_support", True), _grid(CREDIT_DTE)),
    SetupSpec("star_resistance", _candle_detector("star_resistance", False), _grid(CREDIT_DTE)),
    SetupSpec("bb_lower", _bb_detector("bb_lower", True), _grid(CREDIT_DTE)),
    SetupSpec("bb_upper", _bb_detector("bb_upper", False), _grid(CREDIT_DTE)),
    SetupSpec("golden_cross", _cross_detector("golden_cross", True), _grid(CREDIT_DTE)),
    SetupSpec("death_cross", _cross_detector("death_cross", False), _grid(CREDIT_DTE)),
]

SETUPS: dict[str, SetupSpec] = {s.name: s for s in _SPECS}
