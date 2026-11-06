"""Cached Alpaca daily history (stock bars, option contracts, option bars).

All fetched data lands in one SQLite file; a `fetched` table records which
ranges are complete so cached ranges are never re-fetched. Nothing is written
unless a whole fetch (every page) succeeded.

Only the past is final. Requests are clamped to end yesterday (by an injectable
clock), and a range is recorded as fetched only through yesterday, so a later run
fetches the newer bars and never keeps a partial current-day bar. Contract lists
for expiries after yesterday are never recorded as complete in the file; within one
History (and one clock day) they are remembered in memory only.
"""
from __future__ import annotations

import sqlite3
import time
from collections import deque
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable, Literal

import pandas as pd

from desk.broker.alpaca import MAX_PAGES

BATCH = 100
_SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_bars(symbol TEXT, adjustment TEXT, day TEXT,
  o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(symbol, adjustment, day));
CREATE TABLE IF NOT EXISTS contracts(underlying TEXT, expiry TEXT, right TEXT,
  symbol TEXT PRIMARY KEY, strike REAL);
CREATE TABLE IF NOT EXISTS option_bars(symbol TEXT, day TEXT, close REAL, volume REAL,
  PRIMARY KEY(symbol, day));
CREATE TABLE IF NOT EXISTS fetched(kind TEXT, key TEXT, start TEXT, end TEXT);
CREATE INDEX IF NOT EXISTS contracts_by_expiry ON contracts(underlying, expiry, right);
CREATE INDEX IF NOT EXISTS fetched_by_key ON fetched(kind, key);
"""


def _utc_start(d: date) -> str:
    return f"{d.isoformat()}T00:00:00Z"


def _utc_end(d: date) -> str:
    # Explicit UTC: Alpaca reads a date-only `end` as end of day in New York time, which for
    # "yesterday" can still be in the future in UTC and is refused as recent SIP data (403).
    return f"{d.isoformat()}T23:59:59Z"


class HistoryError(Exception):
    """A history fetch failed, or its pagination looped / exceeded the page cap."""


@dataclass(frozen=True)
class Contract:
    symbol: str
    underlying: str
    expiry: date
    right: Literal["call", "put"]
    strike: float


def _day(ts: str) -> str:
    return ts[:10]


ONE_DAY = timedelta(days=1)


class History:
    def __init__(self, client, cache_path: str, max_per_minute: int = 180,
                 today: Callable[[], date] | None = None,
                 sleep: Callable[[float], None] | None = None):
        self.client = client
        self.max_per_minute = max_per_minute
        self._today = today or date.today
        self._sleep = sleep or time.sleep
        self._sent: deque[float] = deque()
        self.db = sqlite3.connect(cache_path)
        self.db.executescript(_SCHEMA)
        # In-memory coverage, valid only for the clock day it was recorded on.
        self._session_day: date | None = None
        self._session: dict[tuple[str, str], list[tuple[date, date]]] = {}

    def _yesterday(self) -> date:
        return self._today() - ONE_DAY

    def _session_spans(self, kind: str, key: str) -> list[tuple[date, date]]:
        today = self._today()
        if self._session_day != today:
            self._session_day, self._session = today, {}
        return self._session.setdefault((kind, key), [])

    # ---- plumbing -------------------------------------------------------
    def _throttle(self) -> None:
        now = time.monotonic()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= self.max_per_minute:
            time.sleep(max(0.0, 60 - (now - self._sent[0])))
            self._sent.popleft()
        self._sent.append(time.monotonic())

    RETRY_WAITS = (2, 4, 8, 16)  # seconds; a multi-hour run sees occasional timeouts

    def _call_with_retry(self, base: str, path: str, params: dict):
        """One request, retried with backoff on failure (timeouts, 429, 5xx). Returns (ok, data)."""
        for wait in (*self.RETRY_WAITS, None):
            self._throttle()
            ok, data = self.client._call("GET", base, path, params=params)
            if ok and isinstance(data, dict):
                return ok, data
            if wait is None:
                return ok, data
            self._sleep(wait)

    def _pages(self, base: str, path: str, params: dict):
        """Yield each page's parsed JSON; raise HistoryError on failure/loop/cap."""
        token = None
        seen: set[str] = set()
        while True:
            p = dict(params)
            if token:
                p["page_token"] = token
            ok, data = self._call_with_retry(base, path, p)
            if not ok or not isinstance(data, dict):
                raise HistoryError(f"fetch failed: {path}")
            yield data
            token = data.get("next_page_token")
            if not token:
                return
            if token in seen or len(seen) >= MAX_PAGES:
                raise HistoryError(f"pagination loop or cap: {path}")
            seen.add(token)

    def _covered(self, kind: str, key: str, start: date, end: date) -> bool:
        """True if the union of recorded ranges (file, plus this clock day's memory) covers [start, end]."""
        rows = self.db.execute(
            "SELECT start, end FROM fetched WHERE kind=? AND key=? AND start<=? AND end>=?",
            (kind, key, end.isoformat(), start.isoformat())).fetchall()
        spans = [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in rows]
        spans += self._session_spans(kind, key)
        cur = start
        for a, b in sorted(spans):
            if a > cur:
                break
            cur = max(cur, b + ONE_DAY)
            if cur > end:
                return True
        return cur > end

    def _mark(self, kind: str, key: str, start: date, end: date) -> None:
        """Record [start, end] as fetched: in the file only through yesterday, in memory in full."""
        final_end = min(end, self._yesterday())
        if start <= final_end:
            self.db.execute("INSERT INTO fetched VALUES (?,?,?,?)",
                            (kind, key, start.isoformat(), final_end.isoformat()))
        self._session_spans(kind, key).append((start, end))

    # ---- stock bars -----------------------------------------------------
    def stock_bars(self, symbol: str, start: date, end: date,
                   adjustment: Literal["all", "raw"]) -> pd.DataFrame:
        key = f"{symbol}|{adjustment}"
        req_end = min(end, self._yesterday())
        if start <= req_end and not self._covered("stock_bars", key, start, req_end):
            params = {"timeframe": "1Day", "start": _utc_start(start), "end": _utc_end(req_end),
                      "adjustment": adjustment, "feed": "sip", "limit": 10000}
            rows = []
            for page in self._pages(self.client.s.ALPACA_DATA_URL,
                                    f"/v2/stocks/{symbol}/bars", params):
                for b in page.get("bars") or []:
                    if _day(b["t"]) > req_end.isoformat():
                        continue
                    rows.append((symbol, adjustment, _day(b["t"]), float(b["o"]), float(b["h"]),
                                 float(b["l"]), float(b["c"]), float(b["v"])))
            with self.db:
                self.db.executemany(
                    "INSERT OR REPLACE INTO stock_bars VALUES (?,?,?,?,?,?,?,?)", rows)
                self._mark("stock_bars", key, start, req_end)
        cur = self.db.execute(
            "SELECT day,o,h,l,c,v FROM stock_bars WHERE symbol=? AND adjustment=? "
            "AND day>=? AND day<=? ORDER BY day",
            (symbol, adjustment, start.isoformat(), req_end.isoformat()))
        data = cur.fetchall()
        df = pd.DataFrame(data, columns=["day", "open", "high", "low", "close", "volume"])
        df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("day")))
        return df.astype(float)

    # ---- contracts ------------------------------------------------------
    def _fetch_contracts(self, params: dict) -> list[tuple]:
        out: dict[str, tuple] = {}
        for status in ("active", "inactive"):
            p = {**params, "status": status, "limit": 10000}
            for page in self._pages(self.client.s.ALPACA_TRADING_URL,
                                    "/v2/options/contracts", p):
                for c in page.get("option_contracts") or []:
                    out[c["symbol"]] = (c["underlying_symbol"], c["expiration_date"],
                                        c["type"], c["symbol"], float(c["strike_price"]))
        return list(out.values())

    def _store_contracts(self, rows: list[tuple]) -> None:
        self.db.executemany("INSERT OR REPLACE INTO contracts VALUES (?,?,?,?,?)", rows)

    @staticmethod
    def _to_contract(r: tuple) -> Contract:
        underlying, expiry, right, symbol, strike = r
        return Contract(symbol, underlying, date.fromisoformat(expiry), right, strike)

    def contracts(self, underlying: str, expiry: date,
                  right: Literal["call", "put"]) -> list[Contract]:
        key = f"{underlying}|{expiry.isoformat()}|{right}"
        # An expiries() fetch takes every contract (both rights) of the expiries in its range.
        if not (self._covered("contracts", key, expiry, expiry)
                or self._covered("expiries", underlying, expiry, expiry)):
            rows = self._fetch_contracts({
                "underlying_symbols": underlying, "type": right,
                "expiration_date": expiry.isoformat()})
            with self.db:
                self._store_contracts(rows)
                self._mark("contracts", key, expiry, expiry)
        cur = self.db.execute(
            "SELECT underlying,expiry,right,symbol,strike FROM contracts "
            "WHERE underlying=? AND expiry=? AND right=? ORDER BY strike",
            (underlying, expiry.isoformat(), right))
        return [self._to_contract(r) for r in cur.fetchall()]

    def expiries(self, underlying: str, start: date, end: date) -> list[date]:
        if not self._covered("expiries", underlying, start, end):
            rows = self._fetch_contracts({
                "underlying_symbols": underlying,
                "expiration_date_gte": start.isoformat(),
                "expiration_date_lte": end.isoformat()})
            with self.db:
                self._store_contracts(rows)
                self._mark("expiries", underlying, start, end)
        cur = self.db.execute(
            "SELECT DISTINCT expiry FROM contracts WHERE underlying=? AND expiry>=? "
            "AND expiry<=? ORDER BY expiry",
            (underlying, start.isoformat(), end.isoformat()))
        return [date.fromisoformat(r[0]) for r in cur.fetchall()]

    # ---- option bars ----------------------------------------------------
    def option_bars(self, symbols: list[str], start: date, end: date) -> dict[str, pd.DataFrame]:
        req_end = min(end, self._yesterday())
        missing = [] if start > req_end else [
            s for s in dict.fromkeys(symbols) if not self._covered("option_bars", s, start, req_end)]
        for i in range(0, len(missing), BATCH):
            batch = missing[i:i + BATCH]
            params = {"symbols": ",".join(batch), "timeframe": "1Day",
                      "start": _utc_start(start), "end": _utc_end(req_end), "limit": 10000}
            rows = []
            for page in self._pages(self.client.s.ALPACA_DATA_URL,
                                    "/v1beta1/options/bars", params):
                for sym, bars in (page.get("bars") or {}).items():
                    for b in bars:
                        if _day(b["t"]) > req_end.isoformat():
                            continue
                        rows.append((sym, _day(b["t"]), float(b["c"]), float(b["v"])))
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO option_bars VALUES (?,?,?,?)", rows)
                for s in batch:
                    self._mark("option_bars", s, start, req_end)
        out = {}
        for s in symbols:
            cur = self.db.execute(
                "SELECT day,close,volume FROM option_bars WHERE symbol=? AND day>=? AND day<=? "
                "ORDER BY day", (s, start.isoformat(), req_end.isoformat()))
            df = pd.DataFrame(cur.fetchall(), columns=["day", "close", "volume"])
            df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("day")))
            out[s] = df.astype(float)
        return out
