"""Cached Alpaca daily history (stock bars, option contracts, option bars).

All fetched data lands in one SQLite file; a `fetched` table records which
ranges are complete so cached ranges are never re-fetched. Nothing is written
unless a whole fetch (every page) succeeded.
"""
from __future__ import annotations

import sqlite3
import time
from collections import deque
from dataclasses import dataclass
from datetime import date
from typing import Literal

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
"""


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


class History:
    def __init__(self, client, cache_path: str, max_per_minute: int = 180):
        self.client = client
        self.max_per_minute = max_per_minute
        self._sent: deque[float] = deque()
        self.db = sqlite3.connect(cache_path)
        self.db.executescript(_SCHEMA)

    # ---- plumbing -------------------------------------------------------
    def _throttle(self) -> None:
        now = time.monotonic()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= self.max_per_minute:
            time.sleep(max(0.0, 60 - (now - self._sent[0])))
            self._sent.popleft()
        self._sent.append(time.monotonic())

    def _pages(self, base: str, path: str, params: dict):
        """Yield each page's parsed JSON; raise HistoryError on failure/loop/cap."""
        token = None
        seen: set[str] = set()
        while True:
            p = dict(params)
            if token:
                p["page_token"] = token
            self._throttle()
            ok, data = self.client._call("GET", base, path, params=p)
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
        row = self.db.execute(
            "SELECT 1 FROM fetched WHERE kind=? AND key=? AND start<=? AND end>=? LIMIT 1",
            (kind, key, start.isoformat(), end.isoformat())).fetchone()
        return row is not None

    def _mark(self, kind: str, key: str, start: date, end: date) -> None:
        self.db.execute("INSERT INTO fetched VALUES (?,?,?,?)",
                        (kind, key, start.isoformat(), end.isoformat()))

    # ---- stock bars -----------------------------------------------------
    def stock_bars(self, symbol: str, start: date, end: date,
                   adjustment: Literal["all", "raw"]) -> pd.DataFrame:
        key = f"{symbol}|{adjustment}"
        if not self._covered("stock_bars", key, start, end):
            params = {"timeframe": "1Day", "start": start.isoformat(), "end": end.isoformat(),
                      "adjustment": adjustment, "feed": "sip", "limit": 10000}
            rows = []
            for page in self._pages(self.client.s.ALPACA_DATA_URL,
                                    f"/v2/stocks/{symbol}/bars", params):
                for b in page.get("bars") or []:
                    rows.append((symbol, adjustment, _day(b["t"]), float(b["o"]), float(b["h"]),
                                 float(b["l"]), float(b["c"]), float(b["v"])))
            with self.db:
                self.db.executemany(
                    "INSERT OR REPLACE INTO stock_bars VALUES (?,?,?,?,?,?,?,?)", rows)
                self._mark("stock_bars", key, start, end)
        cur = self.db.execute(
            "SELECT day,o,h,l,c,v FROM stock_bars WHERE symbol=? AND adjustment=? "
            "AND day>=? AND day<=? ORDER BY day",
            (symbol, adjustment, start.isoformat(), end.isoformat()))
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
        if not self._covered("contracts", key, expiry, expiry):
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
        missing = [s for s in dict.fromkeys(symbols)
                   if not self._covered("option_bars", s, start, end)]
        for i in range(0, len(missing), BATCH):
            batch = missing[i:i + BATCH]
            params = {"symbols": ",".join(batch), "timeframe": "1Day",
                      "start": start.isoformat(), "end": end.isoformat(), "limit": 10000}
            rows = []
            for page in self._pages(self.client.s.ALPACA_DATA_URL,
                                    "/v1beta1/options/bars", params):
                for sym, bars in (page.get("bars") or {}).items():
                    for b in bars:
                        rows.append((sym, _day(b["t"]), float(b["c"]), float(b["v"])))
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO option_bars VALUES (?,?,?,?)", rows)
                for s in batch:
                    self._mark("option_bars", s, start, end)
        out = {}
        for s in symbols:
            cur = self.db.execute(
                "SELECT day,close,volume FROM option_bars WHERE symbol=? AND day>=? AND day<=? "
                "ORDER BY day", (s, start.isoformat(), end.isoformat()))
            df = pd.DataFrame(cur.fetchall(), columns=["day", "close", "volume"])
            df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("day")))
            out[s] = df.astype(float)
        return out
