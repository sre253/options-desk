"""ThetaData end-of-day option quotes as the backtest's option-price source.

Wraps the Alpaca-backed History: stock bars, contract lists and expiries still come from it;
only `option_bars` is served from ThetaData's `option_history_eod` (closing NBBO bid/ask, close,
volume, quoted sizes). Requests are per contract over its whole life (one fast call covers both
the entry-day build and the day-by-day simulation), cached in SQLite, throttled to the plan's
request rate, retried on transient errors, and never recorded as complete past yesterday.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from collections import deque
from datetime import date, timedelta
from typing import Callable

import pandas as pd

from desk.backtest.history import HistoryError
from desk.broker.alpaca import parse_occ

# Longest hold is 38 DTE + 10 days expiry tolerance (48 days); 75 covers it with room.
LIFE_BEFORE_EXPIRY = timedelta(days=75)
RETRY_WAITS = (2, 4, 8, 16, 30, 60)  # ~2 minutes
# ThetaData intermittently returns INTERNAL for single contracts, sometimes for many minutes
# (the same request later succeeds). After the retries such a contract is treated as unquoted
# for this run only (not cached, so a later run asks again) and logged. Several in a row means
# the service itself is down, and the run stops rather than silently losing its prices.
MAX_UNAVAILABLE_IN_A_ROW = 5
COLUMNS = ["close", "volume", "bid", "ask", "bid_size", "ask_size"]
_SCHEMA = """
CREATE TABLE IF NOT EXISTS theta_eod(symbol TEXT, day TEXT, close REAL, volume REAL, bid REAL,
  ask REAL, bid_size REAL, ask_size REAL, PRIMARY KEY(symbol, day));
CREATE TABLE IF NOT EXISTS theta_fetched(symbol TEXT, start TEXT, end TEXT);
CREATE INDEX IF NOT EXISTS theta_fetched_by_symbol ON theta_fetched(symbol);
"""


def _f(x) -> float | None:
    """float, or None for None/NaN (pandas object columns can hold None)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


class ThetaOptionHistory:
    def __init__(self, base, client, cache_path: str, max_per_minute: int = 18,
                 today: Callable[[], date] | None = None,
                 sleep: Callable[[float], None] | None = None):
        self.base, self.client = base, client
        self.max_per_minute = max_per_minute
        self._today = today or date.today
        self._sleep = sleep or time.sleep
        self._sent: deque[float] = deque()
        self.db = sqlite3.connect(cache_path)
        self.db.executescript(_SCHEMA)
        self.unavailable: list[str] = []  # contracts that kept failing in this run
        self._failed_in_a_row = 0

    _DELEGATED = ("stock_bars", "contracts", "expiries")

    def __getattr__(self, name):  # only these come from the Alpaca history
        if name in ThetaOptionHistory._DELEGATED:
            return getattr(self.__dict__["base"], name)
        raise AttributeError(name)

    # ---- option bars -------------------------------------------------------------------
    def option_bars(self, symbols: list[str], start: date, end: date) -> dict[str, pd.DataFrame]:
        out = {}
        for sym in dict.fromkeys(symbols):
            _, expiry, _, _ = parse_occ(sym)
            last_final = min(expiry, self._today() - timedelta(days=1))
            req_end = min(end, last_final)
            if sym in self.unavailable:
                out[sym] = self._read(sym, start, end)  # nothing new is fetched for it
                continue
            if start <= req_end and not self._covered(sym, start, req_end):
                # whole life in one call, so the simulation after the build is a cache hit
                try:
                    self._fetch(sym, min(start, expiry - LIFE_BEFORE_EXPIRY), last_final)
                    self._failed_in_a_row = 0
                except HistoryError as exc:
                    self._failed_in_a_row += 1
                    if self._failed_in_a_row >= MAX_UNAVAILABLE_IN_A_ROW:
                        raise HistoryError(f"{self._failed_in_a_row} contracts in a row failed; "
                                           f"ThetaData looks down (last: {exc})") from exc
                    self.unavailable.append(sym)
                    print(f"WARNING: {exc}; treated as unquoted for this run", file=sys.stderr,
                          flush=True)
            out[sym] = self._read(sym, start, end)
        return out

    def _covered(self, sym: str, start: date, end: date) -> bool:
        row = self.db.execute("SELECT 1 FROM theta_fetched WHERE symbol=? AND start<=? AND end>=? "
                              "LIMIT 1", (sym, start.isoformat(), end.isoformat())).fetchone()
        return row is not None

    def _read(self, sym: str, start: date, end: date) -> pd.DataFrame:
        rows = self.db.execute(
            "SELECT day, close, volume, bid, ask, bid_size, ask_size FROM theta_eod "
            "WHERE symbol=? AND day>=? AND day<=? ORDER BY day",
            (sym, start.isoformat(), end.isoformat())).fetchall()
        idx = pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows])
        return pd.DataFrame([r[1:] for r in rows], index=idx, columns=COLUMNS, dtype=float)

    def _fetch(self, sym: str, start: date, end: date) -> None:
        root, expiry, right, strike = parse_occ(sym)
        df = self._request(symbol=root, expiration=expiry, strike=f"{strike:.2f}", right=right,
                           start_date=start, end_date=end, contract=sym)
        rows = []
        if df is not None and len(df):
            for r in df.itertuples(index=False):
                day = pd.Timestamp(r.created).date().isoformat()
                vol = _f(r.volume) or 0.0
                close = _f(r.close) if vol > 0 else None  # a 0.00 close with no trades is no price
                rows.append((sym, day, close, vol, _f(r.bid), _f(r.ask), _f(r.bid_size), _f(r.ask_size)))
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO theta_eod VALUES (?,?,?,?,?,?,?,?)", rows)
            self.db.execute("INSERT INTO theta_fetched VALUES (?,?,?)",
                            (sym, start.isoformat(), end.isoformat()))

    def _request(self, contract: str = "", **kw):
        for wait in (*RETRY_WAITS, None):
            self._throttle()
            try:
                return self.client.option_history_eod(**kw)
            except Exception as exc:  # the client raises its own error types
                if type(exc).__name__ == "NoDataFoundError":
                    return None
                if wait is None:
                    raise HistoryError(f"thetadata option_history_eod failed for {contract}: "
                                      f"{type(exc).__name__}")
                self._sleep(wait)

    def _throttle(self) -> None:
        now = time.monotonic()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= self.max_per_minute:
            self._sleep(max(0.0, 60 - (now - self._sent[0])))
            self._sent.popleft()
        self._sent.append(time.monotonic())
