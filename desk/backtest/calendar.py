"""Earnings blackout and split-factor helpers for the backtest.

The earnings CSV (`symbol,date`, ISO dates) is produced by
`scripts/fetch_earnings.py`. A stock with no calendar entry is treated as
blocked: unknown means unsafe.
"""
from __future__ import annotations

import csv
from datetime import date, timedelta

import pandas as pd

ETFS = frozenset({"SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "GLD", "SLV", "TLT"})
MIN_BLACKOUT = timedelta(days=7)


class EarningsCalendar:
    def __init__(self, dates: dict[str, list[date]]):
        self._dates = {s: sorted(ds) for s, ds in dates.items()}

    @classmethod
    def from_csv(cls, path: str) -> EarningsCalendar:
        dates: dict[str, list[date]] = {}
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                dates.setdefault(row["symbol"], []).append(date.fromisoformat(row["date"]))
        return cls(dates)

    def has(self, symbol: str) -> bool:
        return symbol in self._dates

    def blocks(self, symbol: str, entry: date, until: date) -> bool:
        """True if a report date falls in [entry, max(until, entry + 7 days)]."""
        if symbol in ETFS:
            return False
        if not self.has(symbol):
            return True
        end = max(until, entry + MIN_BLACKOUT)
        return any(entry <= d <= end for d in self._dates[symbol])


def split_factor(adj: pd.DataFrame, raw: pd.DataFrame) -> pd.Series:
    """Per-day raw/adjusted close ratio; multiply an adjusted level by it to get a raw price."""
    idx = adj.index.intersection(raw.index)
    return raw.close.loc[idx] / adj.close.loc[idx]


def to_raw(level: float, factor: pd.Series, day: date) -> float:
    """Convert an adjusted chart level to a raw price on `day`. Raises KeyError if the day is missing."""
    return level * factor.loc[pd.Timestamp(day)]
