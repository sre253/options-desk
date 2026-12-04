"""Market features for the books: ATR, realised vol, trend, day tracker, expected move. Pure."""
from __future__ import annotations

import math
import statistics
from datetime import date, datetime, time

from desk.books.calendar import early_close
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
    """Regular-session open (first price at/after 09:30:00 ET), high and low with their times.
    Prints outside the session are ignored; a print on a new ET date resets the tracker."""

    def __init__(self) -> None:
        self._reset(None)

    def _reset(self, day: date | None) -> None:
        self.day = day
        self.open: float | None = None
        self.open_at: datetime | None = None
        self.high: float | None = None
        self.low: float | None = None
        self.high_at: datetime | None = None
        self.low_at: datetime | None = None

    def update(self, ts: datetime, price: float) -> None:
        if ts.tzinfo is None:
            raise ValueError("DayTracker.update needs a timezone-aware ts")
        local = ts.astimezone(ET)
        if local.date() != self.day:
            self._reset(local.date())
        if local.time() < OPEN or local.time() > (early_close(local.date()) or time(16, 0)):
            return
        if self.open is None:
            self.open, self.open_at = price, ts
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
        if not is_live(q, now) or q.ask < q.bid:
            return None
        mid = (q.bid + q.ask) / 2
        if mid <= 0:
            return None
        mids.append(mid)
    return sum(mids)
