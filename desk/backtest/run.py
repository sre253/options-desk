"""Signal-level runner and the portfolio replay under the percentage risk limits."""
from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date

import pandas as pd

from desk.backtest.construct import Skip, build
from desk.backtest.limits import (
    DAILY_LOSS, KILL_FRAC, NOTIONAL_START, OPEN_RISK, PER_TICKER, PER_TRADE)
from desk.backtest.stock import TIME_EXIT_DAYS, build_stock, simulate_stock
from desk.backtest.simulate import MissingEntryBar, TradeResult, simulate
from desk.setups.candidates import Candidate, scan

# Construction-only params: they do not change which signals the detector emits.
_CONSTRUCTION_PARAMS = {"buffer_atr", "dte", "candidate_id"}
# A day-over-day move in the raw/adjusted factor above this is a split (or a special
# dividend): the raw spot path no longer matches the raw levels fixed at entry.
SPLIT_JUMP = 0.01


@dataclass
class Context:
    history: object
    earnings: object
    fills: object
    exit_params: dict
    feature_frames: dict[str, pd.DataFrame]
    raw_frames: dict[str, pd.DataFrame]
    factors: dict[str, pd.Series]
    equity: float = NOTIONAL_START
    _scan_cache: dict = field(default_factory=dict, init=False, repr=False)
    _entry_days: dict = field(default_factory=dict, init=False, repr=False)

    def entry_days(self, ticker: str) -> list[date]:
        """Sorted dates present in both the raw frame and the factor series."""
        if ticker not in self._entry_days:
            both = self.raw_frames[ticker].index.intersection(self.factors[ticker].index)
            self._entry_days[ticker] = sorted(ts.date() for ts in both)
        return self._entry_days[ticker]

    def signals(self, ticker: str, candidate: Candidate):
        detector_params = tuple(sorted((k, v) for k, v in candidate.params
                                       if k not in _CONSTRUCTION_PARAMS))
        key = (ticker, candidate.setup, detector_params, tuple(candidate.filters))
        if key not in self._scan_cache:
            self._scan_cache[key] = scan(self.feature_frames[ticker], ticker, candidate)
        return self._scan_cache[key]


def _entry_day(signal_day: date, days: list[date]) -> date | None:
    i = bisect_right(days, signal_day)
    return days[i] if i < len(days) else None


def split_in_window(factor: pd.Series, start: date, end: date) -> bool:
    """True if the factor jumps by more than SPLIT_JUMP between two days in [start, end]."""
    w = factor.loc[(factor.index >= pd.Timestamp(start)) & (factor.index <= pd.Timestamp(end))]
    if len(w) < 2:
        return False
    return bool(((w / w.shift(1)).iloc[1:] - 1.0).abs().gt(SPLIT_JUMP).any())


def _level(sig) -> tuple:
    if sig.structure == "iron_condor":
        return (sig.floor, sig.ceiling)
    return (sig.floor if sig.floor is not None else sig.ceiling,)


def _levels_differ(a: tuple, b: tuple, atr: float) -> bool:
    for x, y in zip(a, b):
        if (x is None) != (y is None):
            return True
        if x is not None and abs(x - y) > 0.5 * atr:
            return True
    return False


def _call_spread_signal(sig, features: pd.DataFrame):
    """The stock trade's bet as a call debit spread: target is the setup's own target, else
    2R above the signal-day close (stock-trade rule); None if there is no stop level."""
    if sig.invalid_below is None:
        return None
    target = sig.target
    if target is None:
        close = float(features.close.loc[pd.Timestamp(sig.day)])
        target = close + 2 * (close - sig.invalid_below)
    return replace(sig, structure="call_debit", target=target)


def signal_level(candidate: Candidate, tickers, start: date, end: date,
                 ctx: Context) -> tuple[list[TradeResult], Counter]:
    """One trade per pattern instance. A detection is a new instance if its level moved by
    more than 0.5 ATR or the previous instance's trade has exited; a skipped instance
    lasts while its detections recur on consecutive trading days.

    The de-dup state walks every detection, including those entered before `start`:
    those are built and simulated (not recorded) so an instance open or skipped at the
    window's start is not counted again inside it. Only entries in [start, end] are
    recorded as trades or skips."""
    trades: list[TradeResult] = []
    skips: Counter = Counter()
    params = dict(candidate.params) | {"candidate_id": candidate.id}
    stock = candidate.vehicle == "stock"
    exit_params = ctx.exit_params
    if candidate.vehicle == "put_wide":  # exit only on the chart level, target or time
        exit_params = {**(ctx.exit_params or {}), "stop_mult": math.inf}
    for ticker in tickers:
        raw_df, factor = ctx.raw_frames[ticker], ctx.factors[ticker]
        days = ctx.entry_days(ticker)
        last_level: tuple | None = None
        last_exit: date | None = None  # trade exit, or the latest detection day if skipped
        last_skipped = False
        for sig in ctx.signals(ticker, candidate):
            entry = _entry_day(sig.day, days)
            if entry is None:
                if start <= sig.day <= end:
                    skips["no_days_after_entry"] += 1
                continue
            if entry > end:
                continue
            record = entry >= start  # before start: walk the de-dup state, record nothing
            tally = skips if record else Counter()
            level = _level(sig)
            if last_level is not None and not _levels_differ(level, last_level, sig.atr):
                if last_skipped:
                    i = days.index(last_exit)
                    same = entry <= days[min(i + 1, len(days) - 1)]
                else:
                    same = entry <= last_exit
                if same:
                    if last_skipped:
                        last_exit = entry
                    continue
            last_level, last_exit, last_skipped = level, entry, True
            if stock:
                if sig.direction != "bull":
                    tally["not_bullish"] += 1
                    continue
                pos = build_stock(sig, entry, raw_df, factor, equity=ctx.equity,
                                  earnings=ctx.earnings, candidate_id=candidate.id)
                window_end = days[min(days.index(entry) + TIME_EXIT_DAYS, len(days) - 1)]
            else:
                opt_sig = sig
                if candidate.vehicle == "put_wide":  # always a put credit below the floor
                    if sig.floor is None:
                        tally["no_floor"] += 1
                        continue
                    opt_sig = replace(sig, structure="put_credit")
                if candidate.vehicle == "call_spread":
                    opt_sig = _call_spread_signal(sig, ctx.feature_frames[ticker])
                    if opt_sig is None:
                        tally["no_stop"] += 1
                        continue
                pos = build(opt_sig, entry, raw_df, ctx.history, factor, ctx.fills, params,
                            equity=ctx.equity, earnings=ctx.earnings)
                window_end = None if isinstance(pos, Skip) else pos.expiry
            if isinstance(pos, Skip):
                tally[pos.reason] += 1
                continue
            if split_in_window(factor, entry, window_end):
                tally["split_in_window"] += 1
                continue
            try:
                trade = (simulate_stock(pos, raw_df) if stock
                         else simulate(pos, ctx.history, raw_df, ctx.fills, exit_params))
            except MissingEntryBar:
                tally["no_entry_bar"] += 1
                continue
            except ValueError:
                tally["no_days_after_entry"] += 1
                continue
            if record:
                trades.append(trade)
            last_exit, last_skipped = trade.exit_day, False
    return trades, skips


@dataclass(frozen=True)
class PortfolioResult:
    final_equity: float
    peak_equity: float
    max_drawdown_frac: float
    kill_switch_day: date | None
    taken: int
    blocked: Counter
    return_pct: float  # final / start - 1


_OPPOSITE = {"bull": "bear", "bear": "bull"}


def _units(t: TradeResult, equity: float) -> int:
    """Units of t affordable on `equity`: the per-trade limit, full cost for stocks, and
    never more than the entry-day liquidity cap the trade was built under."""
    if t.unit_max_loss <= 0 or t.qty <= 0:  # no defined unit risk: never sized
        return 0
    q = math.floor(PER_TRADE * equity / t.unit_max_loss)
    if t.max_qty is not None:
        q = min(q, t.max_qty)
    if t.unit_cost > 0:
        q = min(q, math.floor(equity / t.unit_cost))
    return max(q, 0)


def _unit_cash(t: TradeResult) -> float:
    """Cash one unit ties up with no margin: the share price, or an option's worst case."""
    return t.unit_cost if t.unit_cost > 0 else t.unit_max_loss


@dataclass(frozen=True)
class _Open:
    trade: TradeResult
    scale: float  # q / trade.qty
    worst: float  # unit_max_loss * q
    cash: float  # cash tied up (no margin): stock cost, or the option's worst case
    marks: dict

    def mark(self, day: date) -> float:
        return self.scale * self.marks.get(day, 0.0)


def portfolio(trades: list[TradeResult], start_equity: float = NOTIONAL_START) -> PortfolioResult:
    """Replay trades in date order under the percentage limits, re-sizing each entry to the
    equity realised by its entry day (after that day's exits)."""
    days = sorted({t.entry_day for t in trades} | {t.exit_day for t in trades}
                  | {d for t in trades for d, _ in t.marks})
    entries: dict[date, list[TradeResult]] = {}
    for t in sorted(trades, key=lambda t: (t.entry_day, t.ticker, t.candidate_id)):
        entries.setdefault(t.entry_day, []).append(t)

    equity = peak = start_equity
    open_pos: list[_Open] = []
    blocked: Counter = Counter()
    taken, max_dd, kill_day = 0, 0.0, None
    for day in days:
        realized_today = 0.0
        for o in [o for o in open_pos if o.trade.exit_day <= day]:
            open_pos.remove(o)
            pnl = o.scale * o.trade.pnl
            equity += pnl
            realized_today += pnl
        peak = max(peak, equity)
        open_marks = sum(o.mark(day) for o in open_pos)
        if kill_day is None and equity + open_marks <= KILL_FRAC * peak:
            kill_day = day
        for t in entries.get(day, []):
            q = _units(t, equity)
            # No margin: open stock cost + open option worst cases + the new trade <= equity.
            unit_cash = _unit_cash(t)
            cash_ok = True
            if q > 0:
                free = equity - sum(o.cash for o in open_pos)
                q = min(q, max(0, math.floor(free / unit_cash)))
                cash_ok = q > 0
            worst = t.unit_max_loss * q
            on_ticker = [o for o in open_pos if o.trade.ticker == t.ticker]
            if kill_day is not None:
                reason = "kill_switch"
            elif q == 0:
                reason = "unaffordable" if cash_ok else "cash_limit"
            # Daily loss = today's realised P&L plus the cumulative unrealised loss of every
            # open position (not just today's change in marks). Intentionally conservative:
            # an old drawdown still on the book keeps counting against new entries.
            elif realized_today + min(0.0, open_marks) <= -DAILY_LOSS * equity:
                reason = "daily_loss_limit"
            elif sum(o.worst for o in open_pos) + worst > OPEN_RISK * equity:
                reason = "open_risk_cap"
            elif sum(o.worst for o in on_ticker) + worst > PER_TICKER * equity:
                reason = "ticker_risk_cap"
            elif any(o.trade.direction == _OPPOSITE.get(t.direction) for o in on_ticker):
                reason = "conflicting_position"
            else:
                reason = None
            if reason:
                blocked[reason] += 1
                continue
            o = _Open(t, q / t.qty, worst, unit_cash * q, dict(t.marks))
            open_pos.append(o)
            open_marks += o.mark(day)
            taken += 1
        mtm = equity + open_marks
        max_dd = max(max_dd, (peak - mtm) / peak if peak > 0 else 0.0)
    return PortfolioResult(equity, peak, max_dd, kill_day, taken, blocked,
                           equity / start_equity - 1.0)
