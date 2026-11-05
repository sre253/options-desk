"""Trade-list summary statistics. A win is net P&L after fees > 0."""
from __future__ import annotations

from dataclasses import dataclass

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
    return Metrics(
        n=n, wins=len(wins), win_rate=len(wins) / n, pnl=total,
        pnl_by_year=dict(sorted(by_year.items())), expectancy=total / n,
        avg_win=sum(wins) / len(wins) if wins else 0.0,
        avg_loss=sum(losses) / len(losses) if losses else 0.0,
        worst=min(t.pnl for t in trades))
