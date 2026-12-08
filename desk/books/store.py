"""books.db: recorded quotes, watched contracts, settlements, alert cursors and recorder events.
Timestamps are UTC ISO-8601 text; expiry/day are ISO dates.

book_carry (X4): the open positions each account carries out of a day's final replay, one JSON
row per position (desk.books.replay carry rows), read by the next session's replay.

quotes (Ruling R33): one row per distinct quote (symbol, ts, bid, ask, last), where ts is the
exchange quoteTime. seen_first/seen_last are the poll times it was first and last observed: a
repeat poll of an unchanged quote moves seen_last instead of inserting."""
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from desk.books.calendar import is_session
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
create table if not exists screen_reads (
    channel text not null, message_id integer not null, sha256 text not null, posted_at text,
    model text, prompt_version text, status text, spreads_json text, read_at text,
    attempts integer not null default 0, media_read_at text, primary key (channel, message_id));
create index if not exists screen_reads_sha on screen_reads (sha256);
create table if not exists screen_calls (read_at text not null);
create index if not exists screen_calls_at on screen_calls (read_at);
create table if not exists alerts_sent (
    key text primary key, sent_at text, status text not null default 'sent');
create table if not exists book_days (
    account text not null, day text not null, pnl real, trades int, wins int, losses int,
    worst_loss real, breach int, realised real, marked real, primary key (account, day));
create table if not exists book_carry (
    day text not null, account text not null, key text not null, json text not null,
    primary key (day, account, key));
create table if not exists paper_outbox (
    day text not null, seq int not null, key text not null, text text not null,
    primary key (day, seq));
"""

# Built once by the operator (scripts/build_quote_index.py) in the recorder-idle window, never
# at startup: on a multi-GB quotes table it holds the write lock for minutes. The quote loader
# (replay.SqliteQuoteSource) range-scans it when present and still works, slower, without it.
QUOTE_INDEX = "quotes_sym_last"
QUOTE_INDEX_SQL = f"create index if not exists {QUOTE_INDEX} on quotes (symbol, seen_last)"


def _utc_iso(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


def _ok_screen_rows(conn, channel: str):
    """(row, posted_at) of the ok screen reads of a channel; a row without a parseable
    posted_at (a round-0 row) is skipped."""
    for r in conn.execute(
            "select * from screen_reads"     # *: a read-only round-1 db has no media_read_at
            " where channel=? and status='ok' order by message_id", (channel,)):
        try:
            posted = datetime.fromisoformat(r["posted_at"])
        except (TypeError, ValueError):
            continue
        yield r, posted


class BooksStore:
    def __init__(self, path, timeout: float = 5.0):
        """timeout: seconds to wait on a lock. The recorder keeps sqlite's 5 s (its 3 s tick
        must not stall); the paper runner (desk.books.live) passes 30."""
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), timeout=timeout)
        self.conn.row_factory = sqlite3.Row
        self._migrate()
        self.conn.executescript(SCHEMA)
        cols = [r["name"] for r in self.conn.execute("pragma table_info(screen_reads)")]
        if "media_read_at" not in cols:     # a round-1 table: the media receipt time
            with self.conn:
                self.conn.execute("alter table screen_reads add column media_read_at text")

    def _migrate_screen_reads(self) -> None:
        """Round-0 screen_reads was keyed by sha256 alone: rebuild keyed by (channel, message_id)."""
        info = self.conn.execute("pragma table_info(screen_reads)").fetchall()
        if not any(r["name"] == "sha256" and r["pk"] == 1 for r in info):
            return
        with self.conn:
            self.conn.execute("alter table screen_reads rename to screen_reads_old")
            self.conn.execute("drop index if exists screen_reads_chan")
        self.conn.executescript(SCHEMA)
        with self.conn:
            self.conn.execute(
                "insert or ignore into screen_reads (channel, message_id, sha256, posted_at, model,"
                " prompt_version, status, spreads_json, read_at, attempts) select channel,"
                " message_id, sha256, posted_at, model, prompt_version, status, spreads_json,"
                " read_at, attempts from screen_reads_old where channel is not null")
            self.conn.execute("insert into screen_calls (read_at) select read_at from"
                              " screen_reads_old where read_at is not null")
            self.conn.execute("drop table screen_reads_old")

    def _migrate(self) -> None:
        """Pre-R33 quotes table (primary key symbol, ts; no observation columns): rebuild it
        with seen_first = seen_last = ts for the existing rows."""
        self._migrate_screen_reads()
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
        """Insert or replace one row per (symbol, day); returns the number of bars written.
        A bar dated on a non-session day (the broker's weekend row, flat at Friday's close) is
        dropped: it would add a zero range to the ATR."""
        bars = [b for b in bars if is_session(b.day)]
        with self.conn:
            self.conn.executemany(
                "insert or replace into daily_bars (symbol, day, open, high, low, close)"
                " values (?, ?, ?, ?, ?, ?)",
                [(symbol, b.day.isoformat(), b.open, b.high, b.low, b.close) for b in bars])
        return len(bars)

    def daily_bars(self, symbol: str, before: date, n: int) -> list[DailyBar]:
        """The latest n session-day bars with day < before, oldest first (a stored weekend or
        holiday row is skipped)."""
        rows = self.conn.execute(
            "select day, open, high, low, close from daily_bars where symbol = ? and day < ?"
            " order by day desc", (symbol, before.isoformat()))
        out = []
        for r in rows:
            d = date.fromisoformat(r["day"])
            if not is_session(d):
                continue
            out.append(DailyBar(d, r["open"], r["high"], r["low"], r["close"]))
            if len(out) == n:
                break
        return out[::-1]

    # --- screenshot reads (desk.books.screenshots) -------------------------------------------
    def screen_read_row(self, channel: str, message_id: int) -> sqlite3.Row | None:
        return self.conn.execute("select * from screen_reads where channel=? and message_id=?",
                                 (channel, message_id)).fetchone()

    def screen_ok_copy(self, sha256: str, model: str, prompt_version: str) -> str | None:
        """spreads_json of an ok read of the same image by the same model and prompt, if any."""
        r = self.conn.execute(
            "select spreads_json from screen_reads where sha256=? and model=? and"
            " prompt_version=? and status='ok' limit 1", (sha256, model, prompt_version)).fetchone()
        return r[0] if r else None

    def add_screen_call(self, at: datetime) -> None:
        with self.conn:
            self.conn.execute("insert into screen_calls (read_at) values (?)", (_utc_iso(at),))

    def put_screen_read(self, channel: str, message_id: int, sha256: str, posted_at: str,
                        model: str, prompt_version: str, status: str, spreads_json: str,
                        read_at: datetime, counts_attempt: bool = True,
                        media_read_at: str | None = None) -> None:
        """Insert or replace the read of one message's image. attempts counts counted failures
        and successes of real calls (a transient error passes counts_attempt=False).
        media_read_at is when the image itself was received (channel_media.read_at)."""
        inc = 1 if counts_attempt else 0
        with self.conn:
            self.conn.execute(
                "insert into screen_reads (channel, message_id, sha256, posted_at, model,"
                " prompt_version, status, spreads_json, read_at, attempts, media_read_at)"
                " values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " on conflict (channel, message_id) do update set sha256=excluded.sha256,"
                " posted_at=excluded.posted_at, model=excluded.model,"
                " prompt_version=excluded.prompt_version, status=excluded.status,"
                " spreads_json=excluded.spreads_json, read_at=excluded.read_at,"
                " media_read_at=excluded.media_read_at,"
                " attempts=screen_reads.attempts + ?",
                (channel, message_id, sha256, posted_at, model, prompt_version, status,
                 spreads_json, _utc_iso(read_at), inc, media_read_at, inc))

    def screen_calls_between(self, start: datetime, end: datetime) -> int:
        """API calls made in [start, end)."""
        return self.conn.execute(
            "select count(*) from screen_calls where read_at >= ? and read_at < ?",
            (_utc_iso(start), _utc_iso(end))).fetchone()[0]

    def screen_reads(self, channel: str) -> dict:
        """message_id -> (posted_at, [ScreenSpread], received_at) for the ok reads of a
        channel. received_at is the image's receipt (channel_media.read_at), else posted_at."""
        from desk.books.screenshots import spreads_from_json
        out = {}
        for r, posted in _ok_screen_rows(self.conn, channel):
            try:
                got = datetime.fromisoformat(
                    r["media_read_at"] if "media_read_at" in r.keys() else None)
            except (TypeError, ValueError):
                got = posted
            out[r["message_id"]] = (posted, spreads_from_json(r["spreads_json"]), got)
        return out

    # --- paper runner (desk.books.live) ---------------------------------------------------
    def sent_keys(self, prefix: str, statuses=("sent", "failed")) -> set[str]:
        """alerts_sent keys starting with prefix whose status is in statuses (sent and
        failed messages; not the runner's own markers)."""
        marks = ",".join("?" * len(statuses))
        return {r[0] for r in self.conn.execute(
            f"select key from alerts_sent where substr(key, 1, ?) = ? and status in ({marks})",
            (len(prefix), prefix, *statuses))}

    def was_sent(self, key: str) -> bool:
        return self.conn.execute("select 1 from alerts_sent where key=?",
                                 (key,)).fetchone() is not None

    def mark_sent(self, key: str, at: datetime, status: str = "sent") -> None:
        """status: sent, or failed (Telegram refused it permanently; never retried)."""
        with self.conn:
            self.conn.execute(
                "insert or ignore into alerts_sent (key, sent_at, status) values (?, ?, ?)",
                (key, _utc_iso(at), status))

    def put_outbox(self, day: date, items: list[tuple[str, str]]) -> None:
        """The day's final messages (key, text), in send order; replaces any earlier copy."""
        with self.conn:
            self.conn.execute("delete from paper_outbox where day=?", (day.isoformat(),))
            self.conn.executemany(
                "insert into paper_outbox (day, seq, key, text) values (?, ?, ?, ?)",
                [(day.isoformat(), i, k, t) for i, (k, t) in enumerate(items)])

    def outbox(self, day: date) -> list[tuple[str, str]]:
        return [(r["key"], r["text"]) for r in self.conn.execute(
            "select key, text from paper_outbox where day=? order by seq", (day.isoformat(),))]

    def outbox_days(self) -> list[date]:
        return [date.fromisoformat(r[0]) for r in self.conn.execute(
            "select distinct day from paper_outbox order by day")]

    def put_book_days(self, rows: list[dict]) -> None:
        """Upsert one row per (account, day): pnl, trades, wins, losses, worst_loss, breach."""
        with self.conn:
            self.conn.executemany(
                "insert into book_days (account, day, pnl, trades, wins, losses, worst_loss,"
                " breach, realised, marked) values (:account, :day, :pnl, :trades, :wins,"
                " :losses, :worst_loss, :breach, :realised, :marked)"
                " on conflict (account, day) do update set pnl=excluded.pnl,"
                " trades=excluded.trades, wins=excluded.wins, losses=excluded.losses,"
                " worst_loss=excluded.worst_loss, breach=excluded.breach,"
                " realised=excluded.realised, marked=excluded.marked",
                [{"realised": r.get("pnl"), "marked": 0.0, **r,
                  "day": r["day"].isoformat() if isinstance(r["day"], date) else r["day"]}
                 for r in rows])

    def put_carry(self, day: date, account: str, rows: list[dict]) -> None:
        """The positions `account` carries out of `day` (desk.books.replay carry rows, each with
        a "key"): replaces that (day, account)'s earlier copy, so a re-run is idempotent."""
        with self.conn:
            self.conn.execute("delete from book_carry where day=? and account=?",
                              (day.isoformat(), account))
            self.conn.executemany(
                "insert into book_carry (day, account, key, json) values (?, ?, ?, ?)",
                [(day.isoformat(), account, r["key"], json.dumps(r, sort_keys=True))
                 for r in rows])

    def carry(self, day: date) -> dict[str, list[dict]]:
        """account -> the rows carried out of `day`, by key."""
        out: dict[str, list[dict]] = {}
        for r in self.conn.execute(
                "select account, json from book_carry where day=? order by account, key",
                (day.isoformat(),)):
            out.setdefault(r[0], []).append(json.loads(r[1]))
        return out

    def has_quote_index(self) -> bool:
        return self.conn.execute("select 1 from sqlite_master where type='index' and name=?",
                                 (QUOTE_INDEX,)).fetchone() is not None

    def book_days(self, through: date) -> list[dict]:
        """Every book_days row with day <= through, by account then day."""
        return [dict(r) for r in self.conn.execute(
            "select * from book_days where day <= ? order by account, day",
            (through.isoformat(),))]
