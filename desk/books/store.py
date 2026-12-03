"""books.db: recorded quotes, watched contracts, settlements, alert cursors and recorder events.
Timestamps are UTC ISO-8601 text; expiry/day are ISO dates.

quotes (Ruling R33): one row per distinct quote (symbol, ts, bid, ask, last), where ts is the
exchange quoteTime. seen_first/seen_last are the poll times it was first and last observed: a
repeat poll of an unchanged quote moves seen_last instead of inserting."""
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from desk.books.model import DailyBar, Quote

SCHEMA = """
create table if not exists quotes (
    symbol text not null, ts text not null, bid real, ask real, last real, source text not null,
    seen_first text not null, seen_last text not null);
create unique index if not exists quotes_key on quotes (symbol, ts, bid, ask, ifnull(last, 'null'));
create index if not exists quotes_seen on quotes (seen_last, seen_first);
create table if not exists watch (
    symbol text primary key, underlying text not null, expiry text not null,
    added_at text not null, reason text not null);
create table if not exists settlements (
    underlying text not null, day text not null, value real not null, kind text not null,
    primary key (underlying, day));
create table if not exists alert_cursor (
    channel text primary key, last_event_id integer not null);
create table if not exists recorder_events (ts text not null, kind text not null, detail text);
create table if not exists daily_bars (
    symbol text not null, day text not null, open real, high real, low real, close real,
    primary key (symbol, day));
"""


def _utc_iso(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


class BooksStore:
    def __init__(self, path):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self._migrate()
        self.conn.executescript(SCHEMA)

    def _migrate(self) -> None:
        """Pre-R33 quotes table (primary key symbol, ts; no observation columns): rebuild it
        with seen_first = seen_last = ts for the existing rows."""
        cols = [r[1] for r in self.conn.execute("pragma table_info(quotes)")]
        if not cols or "seen_first" in cols:
            return
        # one transaction (no executescript: it commits), so a crash leaves the old table intact
        create = [x.strip() for x in SCHEMA.split(";") if " quotes " in x or "quotes (" in x]
        self.conn.execute("begin")      # explicit: sqlite3 does not open one for DDL
        try:
            self.conn.execute("alter table quotes rename to quotes_old")
            for stmt in create:
                self.conn.execute(stmt)
            self.conn.execute(
                "insert or ignore into quotes (symbol, ts, bid, ask, last, source, seen_first,"
                " seen_last) select symbol, ts, bid, ask, last, source, ts, ts from quotes_old")
            self.conn.execute("drop table quotes_old")
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def add_quotes(self, quotes: list[Quote], source: str, seen_at: datetime | None = None) -> int:
        """Record quotes observed at seen_at (the poll time; default each quote's own
        observation times, else its ts). Returns how many new rows were inserted."""
        n = 0
        with self.conn:
            for q in quotes:
                first = _utc_iso(seen_at or q.first_seen)
                last = _utc_iso(seen_at or q.last_seen)
                key = (q.symbol, _utc_iso(q.ts), q.bid, q.ask, q.last)
                cur = self.conn.execute(
                    "update quotes set seen_last = max(seen_last, ?), seen_first = min(seen_first, ?)"
                    " where symbol = ? and ts = ? and bid is ? and ask is ? and last is ?",
                    (last, first) + key)
                if cur.rowcount:
                    continue
                self.conn.execute(
                    "insert into quotes (symbol, ts, bid, ask, last, source, seen_first, seen_last)"
                    " values (?, ?, ?, ?, ?, ?, ?, ?)", key + (source, first, last))
                n += 1
        return n

    def add_watch(self, symbol: str, underlying: str, expiry: date, added_at: datetime,
                  reason: str) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "insert or ignore into watch (symbol, underlying, expiry, added_at, reason)"
                " values (?, ?, ?, ?, ?)",
                (symbol, underlying, expiry.isoformat(), _utc_iso(added_at), reason))
        return cur.rowcount == 1

    def active_watch(self, now: date) -> list[str]:
        """Symbols whose expiry is today or later. `now` is the trading date (ET)."""
        return [r["symbol"] for r in self.conn.execute(
            "select symbol from watch where expiry >= ? order by symbol", (now.isoformat(),))]

    def active_underlyings(self, now: date) -> list[str]:
        return [r["underlying"] for r in self.conn.execute(
            "select distinct underlying from watch where expiry >= ? order by underlying",
            (now.isoformat(),))]

    def expiring_underlyings(self, day: date) -> list[str]:
        return [r["underlying"] for r in self.conn.execute(
            "select distinct underlying from watch where expiry = ? order by underlying",
            (day.isoformat(),))]

    def has_settlement(self, underlying: str, day: date) -> bool:
        return self.conn.execute("select 1 from settlements where underlying=? and day=?",
                                 (underlying, day.isoformat())).fetchone() is not None

    def add_settlement(self, underlying: str, day: date, value: float, kind: str) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "insert or ignore into settlements (underlying, day, value, kind)"
                " values (?, ?, ?, ?)", (underlying, day.isoformat(), value, kind))
        return cur.rowcount == 1

    def cursor(self, channel: str) -> int:
        r = self.conn.execute("select last_event_id from alert_cursor where channel=?",
                              (channel,)).fetchone()
        return r["last_event_id"] if r else 0

    def set_cursor(self, channel: str, event_id: int) -> None:
        with self.conn:
            self.conn.execute(
                "insert into alert_cursor (channel, last_event_id) values (?, ?)"
                " on conflict(channel) do update set last_event_id=excluded.last_event_id",
                (channel, event_id))

    def add_event(self, ts: datetime, kind: str, detail: str | None) -> None:
        with self.conn:
            self.conn.execute("insert into recorder_events (ts, kind, detail) values (?, ?, ?)",
                              (_utc_iso(ts), kind, detail))

    def events(self, kind: str | None = None) -> list[dict]:
        q = "select * from recorder_events" + (" where kind=?" if kind else "") + " order by rowid"
        return [dict(r) for r in self.conn.execute(q, (kind,) if kind else ())]

    def add_daily_bars(self, symbol: str, bars: list[DailyBar]) -> int:
        """Insert or replace one row per (symbol, day); returns the number of bars written."""
        with self.conn:
            self.conn.executemany(
                "insert or replace into daily_bars (symbol, day, open, high, low, close)"
                " values (?, ?, ?, ?, ?, ?)",
                [(symbol, b.day.isoformat(), b.open, b.high, b.low, b.close) for b in bars])
        return len(bars)

    def daily_bars(self, symbol: str, before: date, n: int) -> list[DailyBar]:
        """The latest n bars with day < before, oldest first."""
        rows = self.conn.execute(
            "select day, open, high, low, close from daily_bars where symbol = ? and day < ?"
            " order by day desc limit ?", (symbol, before.isoformat(), n)).fetchall()
        return [DailyBar(date.fromisoformat(r["day"]), r["open"], r["high"], r["low"], r["close"])
                for r in reversed(rows)]
