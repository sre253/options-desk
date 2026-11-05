"""Signal-level runner and the $500 portfolio replay through the real risk gate."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from types import SimpleNamespace

import pandas as pd

from desk import risk
from desk.backtest.construct import Skip, build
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


def signal_level(candidate: Candidate, tickers, start: date, end: date,
                 ctx: Context) -> tuple[list[TradeResult], Counter]:
    trades: list[TradeResult] = []
    skips: Counter = Counter()
    params = dict(candidate.params) | {"candidate_id": candidate.id}
    for ticker in tickers:
        raw_df, factor = ctx.raw_frames[ticker], ctx.factors[ticker]
        days = ctx.entry_days(ticker)
        busy_until: date | None = None
        for sig in ctx.signals(ticker, candidate):
            entry = _entry_day(sig.day, days)
            if entry is None:
                if start <= sig.day <= end:
                    skips["no_days_after_entry"] += 1
                continue
            if not (start <= entry <= end):
                continue
            if busy_until is not None and entry <= busy_until:
                continue
            pos = build(sig, entry, raw_df, ctx.history, factor, ctx.fills, params,
                        earnings=ctx.earnings)
            if isinstance(pos, Skip):
                skips[pos.reason] += 1
                continue
            if split_in_window(factor, entry, pos.expiry):
                skips["split_in_window"] += 1
                continue
            try:
                trade = simulate(pos, ctx.history, raw_df, ctx.fills, ctx.exit_params)
            except MissingEntryBar:
                skips["no_entry_bar"] += 1
                continue
            except ValueError:
                skips["no_days_after_entry"] += 1
                continue
            trades.append(trade)
            busy_until = trade.exit_day
    return trades, skips


@dataclass(frozen=True)
class PortfolioResult:
    final_equity: float
    peak_equity: float
    max_drawdown_frac: float
    kill_switch_day: date | None
    taken: int
    blocked: Counter


def portfolio(trades: list[TradeResult], start_equity: float = 500.0) -> PortfolioResult:
    marks = {id(t): dict(t.marks) for t in trades}
    days = sorted({t.entry_day for t in trades} | {t.exit_day for t in trades}
                  | {d for m in marks.values() for d in m})
    entries: dict[date, list[TradeResult]] = {}
    for t in sorted(trades, key=lambda t: (t.entry_day, t.ticker, t.candidate_id)):
        entries.setdefault(t.entry_day, []).append(t)

    equity = peak = start_equity
    open_trades: list[TradeResult] = []
    blocked: Counter = Counter()
    taken, max_dd, kill_day = 0, 0.0, None
    for day in days:
        realized_today = 0.0
        for t in [t for t in open_trades if t.exit_day <= day]:
            open_trades.remove(t)
            equity += t.pnl
            realized_today += t.pnl
        peak = max(peak, equity)
        if kill_day is None:
            mtm_now = equity + sum(marks[id(o)].get(day, 0.0) for o in open_trades)
            if mtm_now <= risk.KILL_SWITCH_FRAC * peak:
                kill_day = day
        for t in entries.get(day, []):
            open_marks = sum(marks[id(o)].get(day, 0.0) for o in open_trades)
            decision = risk.check(
                SimpleNamespace(max_loss=t.max_loss), equity=equity, peak_equity=peak,
                open_risk=sum(o.max_loss for o in open_trades),
                day_pnl=realized_today + min(0.0, open_marks),
                has_position_on_underlying=any(o.ticker == t.ticker for o in open_trades),
                kill_switch_reset=False)
            reasons = list(decision.reasons)
            if kill_day is not None and "kill_switch" not in reasons:
                reasons.append("kill_switch")
            if "kill_switch" in reasons and kill_day is None:
                kill_day = day  # unreachable in practice: the daily check trips first
            if reasons:
                blocked.update(reasons)
            else:
                open_trades.append(t)
                taken += 1
        mtm = equity + sum(marks[id(o)].get(day, 0.0) for o in open_trades)
        max_dd = max(max_dd, (peak - mtm) / peak if peak > 0 else 0.0)
    return PortfolioResult(equity, peak, max_dd, kill_day, taken, blocked)
