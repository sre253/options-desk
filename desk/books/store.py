"""books.db: recorded quotes, watched contracts, settlements, alert cursors and recorder events.
Timestamps are UTC ISO-8601 text; expiry/day are ISO dates."""
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from desk.books.model import Quote

SCHEMA = """
create table if not exists quotes (
    symbol text not null, ts text not null, bid real, ask real, last real, source text not null,
    primary key (symbol, ts));
create table if not exists watch (
    symbol text primary key, underlying text not null, expiry text not null,
    added_at text not null, reason text not null);
create table if not exists settlements (
    underlying text not null, day text not null, value real not null, kind text not null,
    primary key (underlying, day));
create table if not exists alert_cursor (
    channel text primary key, last_event_id integer not null);
create table if not exists recorder_events (ts text not null, kind text not null, detail text);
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
        self.conn.executescript(SCHEMA)

    def add_quotes(self, quotes: list[Quote], source: str) -> int:
        n = 0
        with self.conn:
            for q in quotes:
                cur = self.conn.execute(
                    "insert or ignore into quotes (symbol, ts, bid, ask, last, source)"
                    " values (?, ?, ?, ?, ?, ?)",
                    (q.symbol, _utc_iso(q.ts), q.bid, q.ask, q.last, source))
                n += cur.rowcount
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
