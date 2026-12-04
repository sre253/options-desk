"""Market features for the books: ATR, realised vol, trend, day tracker, expected move. Pure."""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, time

from desk.books.model import DailyBar, Quote, is_live
from desk.books.schwab import ET, occ_schwab
from desk.strategy.credit_spread import trend

OPEN = time(9, 30)


def atr(bars: list[DailyBar], n: int = 14) -> float | None:
    if len(bars) < n + 1:
        return None
    trs = [max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close))
           for p, b in zip(bars[:-1], bars[1:])]
    return sum(trs[-n:]) / n


def realised_vol(closes: list[float], n: int = 10) -> float | None:
    if len(closes) < n + 1:
        return None
    c = closes[-(n + 1):]
    rets = [math.log(b / a) for a, b in zip(c[:-1], c[1:])]
    return statistics.stdev(rets) * math.sqrt(252)


def trend_of(closes: list[float]):
    return trend(closes, {"sma_fast": 20, "sma_slow": 50})


class DayTracker:
    """Open (first price at/after 09:30:00 ET), high and low with their times."""

    def __init__(self) -> None:
        self.open: float | None = None
        self.high: float | None = None
        self.low: float | None = None
        self.high_at: datetime | None = None
        self.low_at: datetime | None = None

    def update(self, ts: datetime, price: float) -> None:
        if ts.astimezone(ET).time() < OPEN:
            return
        if self.open is None:
            self.open = price
        if self.high is None or price > self.high:
            self.high, self.high_at = price, ts
        if self.low is None or price < self.low:
            self.low, self.low_at = price, ts


def expected_move(quotes: dict[str, Quote], spot: float, root: str, expiry: date,
                  step: float, now: datetime) -> float | None:
    strike = round(spot / step) * step
    mids = []
    for right in ("C", "P"):
        q = quotes.get(occ_schwab(root, expiry, right, strike))
        if not is_live(q, now):
            return None
        mids.append((q.bid + q.ask) / 2)
    return sum(mids)
