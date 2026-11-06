"""Buy-only stock trades: build a long position at the chart stop/target and walk it forward.

Stop = the setup's invalid_below, target = the setup's target or 2R. All exits are
decided on the raw daily close; a gap below the stop realises the full gap loss.
Slippage is 0.05% of price per side, commission is zero. A stop closer than
MIN_STOP_ATR x ATR (raw) to the entry is skipped: its tiny risk inflates R-multiples
and its size, and an ordinary day's noise stops it out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import pandas as pd

from desk.backtest.calendar import to_raw
from desk.backtest.construct import Skip
from desk.backtest.limits import NOTIONAL_START, per_trade_limit
from desk.backtest.simulate import TradeResult

SLIPPAGE = 0.0005
TIME_EXIT_DAYS = 30
EPS = 1e-9
MIN_STOP_ATR = 0.25


@dataclass(frozen=True)
class StockPosition:
    ticker: str
    candidate_id: str
    entry_day: date
    entry_price: float
    stop: float
    target: float
    qty: int
    entry_fees: float = 0.0


def build_stock(signal, entry_day: date, raw_df: pd.DataFrame, factor: pd.Series,
                equity: float = NOTIONAL_START, earnings=None,
                candidate_id: str = "") -> StockPosition | Skip:
    if signal.invalid_below is None:
        return Skip("no_stop")
    ts = pd.Timestamp(entry_day)
    try:
        close = float(raw_df.close.loc[ts])
        atr_raw = signal.atr * float(factor.loc[ts])
        stop = float(to_raw(signal.invalid_below, factor, entry_day))
        target = None if signal.target is None else float(to_raw(signal.target, factor, entry_day))
    except KeyError:
        return Skip("no_stop")
    entry = close * (1 + SLIPPAGE)
    if stop >= entry:
        return Skip("no_stop")
    if entry - stop < MIN_STOP_ATR * atr_raw:
        return Skip("stop_too_tight")
    if target is None:
        target = entry + 2 * (entry - stop)
    elif target <= entry:
        return Skip("target_le_entry")
    if earnings is not None:
        later = [d for d in raw_df.index if d > ts]
        end = (later[:TIME_EXIT_DAYS][-1] if later else ts).date()
        if earnings.blocks(signal.ticker, entry_day, end):
            return Skip("earnings_blackout")
    qty = min(int((per_trade_limit(equity) + EPS) // (entry - stop)), int((equity + EPS) // entry))
    if qty < 1:
        return Skip("over_cap")
    return StockPosition(signal.ticker, candidate_id, entry_day, entry, stop, target, qty)


def simulate_stock(pos: StockPosition, raw_df: pd.DataFrame) -> TradeResult:
    days = [ts for ts in raw_df.index if pos.entry_day < ts.date()]
    if not days:
        raise ValueError("raw_df has no trading days after entry")
    unit_max_loss = pos.entry_price - pos.stop
    marks: list[tuple[date, float]] = []
    reason, ts, close = "data_end", days[-1], float(raw_df.close.loc[days[-1]])
    for n, day in enumerate(days, start=1):
        close = float(raw_df.close.loc[day])
        marks.append((day.date(), (close - pos.entry_price) * pos.qty))
        if close <= pos.stop:
            reason = "stop"
        elif close >= pos.target:
            reason = "target"
        elif n >= TIME_EXIT_DAYS:
            reason = "time_exit"
        else:
            continue
        ts = day
        break
    exit_price = close * (1 - SLIPPAGE)
    pnl = (exit_price - pos.entry_price) * pos.qty - pos.entry_fees
    return TradeResult(pos.ticker, pos.candidate_id, "stock_long", pos.entry_day, ts.date(), reason,
                       pnl, unit_max_loss * pos.qty, tuple(marks), False, pos.qty, unit_max_loss,
                       "bull", pos.entry_price)
