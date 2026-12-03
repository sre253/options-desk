"""Shared value types for the books package."""
from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class Quote:
    """ts is the exchange quoteTime (the last change; never invented, R9). seen_first/seen_last
    are the UTC poll times this exact quote was first and last observed (R33); unset, both are
    ts. Freshness and fills use observation time, not ts."""
    symbol: str
    ts: datetime
    bid: float
    ask: float
    last: float | None = None
    seen_first: datetime | None = None
    seen_last: datetime | None = None
    close: float | None = None      # regular-session close (Schwab regularMarketLastPrice), if sent

    @property
    def first_seen(self) -> datetime:
        return self.seen_first or self.ts

    @property
    def last_seen(self) -> datetime:
        return self.seen_last or self.seen_first or self.ts


MAX_AGE_S = 5.0     # a quote is live at t if first_seen <= t and t - last_seen <= MAX_AGE_S


def is_live(quote: "Quote | None", now: datetime, max_age_s: float = MAX_AGE_S) -> bool:
    """Is this the live quote at `now`: observed by then and seen within the freshness bar."""
    return (quote is not None and quote.first_seen <= now
            and (now - quote.last_seen).total_seconds() <= max_age_s)


@dataclass(frozen=True)
class DailyBar:
    """One regular-session daily bar; day is the ET calendar date."""
    day: date
    open: float
    high: float
    low: float
    close: float
