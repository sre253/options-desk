"""Trade-list summary statistics. A win is net P&L after fees > 0.

R-multiple of a trade = pnl / max_loss (both position totals); trades with no defined
risk (max_loss <= 0) are left out of avg_r and median_r. median_r is reported beside
avg_r because a few small-risk trades can dominate the mean."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median

from desk.backtest.simulate import TradeResult


@dataclass(frozen=True)
class Metrics:
    n: int
    wins: int
    win_rate: float
    pnl: float
    pnl_by_year: dict[int, float]  # by entry year
    expectancy: float
    avg_win: float
    avg_loss: float  # mean pnl of non-winning trades (<= 0)
    worst: float
    avg_r: float = 0.0
    median_r: float = 0.0
    return_pct: float | None = None  # from a portfolio run; None for signal-level summaries


def summarize(trades: list[TradeResult]) -> Metrics:
    n = len(trades)
    if n == 0:
        return Metrics(0, 0, 0.0, 0.0, {}, 0.0, 0.0, 0.0, 0.0)
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [t.pnl for t in trades if t.pnl <= 0]
    by_year: dict[int, float] = {}
    for t in trades:
        by_year[t.entry_day.year] = by_year.get(t.entry_day.year, 0.0) + t.pnl
    total = sum(t.pnl for t in trades)
    rs = [t.pnl / t.max_loss for t in trades if t.max_loss > 0]
    return Metrics(
        n=n, wins=len(wins), win_rate=len(wins) / n, pnl=total,
        pnl_by_year=dict(sorted(by_year.items())), expectancy=total / n,
        avg_win=sum(wins) / len(wins) if wins else 0.0,
        avg_loss=sum(losses) / len(losses) if losses else 0.0,
        worst=min(t.pnl for t in trades), avg_r=sum(rs) / len(rs) if rs else 0.0,
        median_r=median(rs) if rs else 0.0)


def buy_and_hold(adj_df, start, end) -> float | None:
    """Benchmark: return from the first close on/after `start` to the last close on/before
    `end` (split- and dividend-adjusted frame). None if the window has no bars."""
    import pandas as pd
    window = adj_df.close[(adj_df.index >= pd.Timestamp(start)) & (adj_df.index <= pd.Timestamp(end))]
    if len(window) < 2:
        return None
    return float(window.iloc[-1] / window.iloc[0] - 1)
