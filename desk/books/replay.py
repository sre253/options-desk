"""Deterministic one-day replay of a channel's alerts through paper books.

Pure logic except load_replay_input (reads books.db and channels.db, the latter read-only).
Clock: whole seconds from the earlier of 09:30 ET and the first alert's read_at to the settlement
time (close + 15 min). Alerts are applied at their read_at, before that second's tick (R43:
t1_follow acts on them at receipt at any hour; R42: t1_disciplined holds those received before
09:45 ET and decides them at 09:45). Before 09:30, seconds when no book has a working order or a
position are skipped to the next alert. Each tick: (1) try_fill every working
order, (2) each book's on_tick, (3) settlement at the settlement time, (4) a mark on whole minutes
(before 09:30 only refreshing an open position's last mark; no ledger point). Every book gets its own fresh account;
books share only read-only inputs.
"""
from __future__ import annotations

import sqlite3
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol

from desk.alerts_rc import (EntryAlert, OpenRef, _norm_symbol, link_exit, parse,
                            resolve_alert_expiry)
from desk.books.account import DayRecord, EquityPoint, SimAccount
from desk.books.calendar import early_close, is_session, load_events
from desk.books.followers import (AlertKey, BookCtx, DecisionRow, Shared, TradeRecord,
                                  alert_key)
from desk.books.governor import underlying
from desk.books.model import Quote
from desk.books.sim import CLOSE, ET, OPEN, combo_quote, try_fill

__all__ = ["AlertKey", "BookResult", "ChannelEventRow", "DecisionRow", "ListQuoteSource",
           "QuoteSource", "ReplayInput", "TradeRecord", "load_replay_input", "run_replay",
           "settlement_time"]

PROBE = 1e18     # limit that passes any price check: used to test only freshness and hours
SCREEN_WINDOW = timedelta(seconds=120)  # R51: a screenshot this close to a generic exit names it


@dataclass(frozen=True)
class ChannelEventRow:
    id: int
    channel: str
    message_id: int
    kind: str               # new | edit | delete
    posted_at: datetime     # aware UTC
    text: str
    read_at: datetime       # aware UTC


class QuoteSource(Protocol):
    """latest(): per symbol, the quote most recently first observed at or before now (its
    seen_first/seen_last carry the observation times; desk.books.model.is_live decides
    freshness). times(): observation start times in [start, end]."""
    def latest(self, symbols, now: datetime) -> dict[str, Quote]: ...
    def times(self, start: datetime, end: datetime) -> list[datetime]: ...


class ListQuoteSource:
    """In-memory quotes, bisect-indexed per symbol on first observation time."""

    def __init__(self, quotes: list[Quote]):
        by: dict[str, list[Quote]] = {}
        for q in quotes:
            by.setdefault(q.symbol, []).append(q)
        self._q = {s: sorted(v, key=lambda q: (q.first_seen, q.ts)) for s, v in by.items()}
        self._ts = {s: [q.first_seen for q in v] for s, v in self._q.items()}

    def latest(self, symbols, now: datetime) -> dict[str, Quote]:
        out = {}
        for s in symbols:
            ts = self._ts.get(s)
            if not ts:
                continue
            i = bisect_right(ts, now)
            if i:
                out[s] = self._q[s][i - 1]
        return out

    def times(self, start: datetime, end: datetime) -> list[datetime]:
        return sorted({t for ts in self._ts.values() for t in ts if start <= t <= end})


@dataclass(frozen=True)
class ReplayInput:
    day: date
    events: list[ChannelEventRow]
    quotes: QuoteSource
    settlements: dict           # underlying -> settlement value
    prev_close: dict[str, float]    # account name -> previous close equity
    calendar: tuple = ()        # economic events (desk.books.calendar.Event)
    # the channel's screenshot reads: message_id -> (posted_at, [ScreenSpread]) or
    # (posted_at, [ScreenSpread], received_at | None) (R51; a link acts from the image's
    # receipt, channel_media.read_at, C1)
    screens: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BookResult:
    account: str
    trades: list[TradeRecord]
    equity: list[EquityPoint]
    decisions: list[DecisionRow]
    day: DayRecord
    open_marks: dict = field(default_factory=dict)  # AlertKey -> per-spread cost_to_close at the final mark (open trades)
    open_qty: dict = field(default_factory=dict)    # AlertKey -> contracts of each open trade


def settlement_time(day: date) -> datetime:
    return datetime.combine(day, early_close(day) or CLOSE, ET) + timedelta(minutes=15)


def close_time(day: date) -> datetime:
    return datetime.combine(day, early_close(day) or CLOSE, ET)


def prev_session(day: date) -> date:
    prev = day - timedelta(days=1)
    while not is_session(prev):
        prev -= timedelta(days=1)
    return prev


def _same_spread(s, a: EntryAlert) -> bool:
    return ((_norm_symbol(s.underlying), s.right.upper(), float(s.short), float(s.long))
            == (a.underlying, a.right, a.short, a.long))


def _exit_screens(screens: dict, events: list[ChannelEventRow], parsed: dict) -> list[tuple]:
    """(posted_at, received_at, spreads) of the screenshots that may name an exit's spread, in
    message order. received_at is the image's receipt (the follower sees it then), else its
    posted_at; Claude's read time is desk latency and does not count. A
    screenshot of an entry (in an entry message, or posted within SCREEN_WINDOW after an entry
    whose spread it shows) is a fill, not an exit link (I4)."""
    entries: dict[int, tuple] = {}
    for ev in events:
        es = [a for a in parsed[ev.id] if isinstance(a, EntryAlert)]
        if ev.kind == "new" and es:
            entries.setdefault(ev.message_id, (ev.posted_at, es))
    out = []
    for mid, v in sorted(screens.items()):
        posted, spreads = v[0], v[1]
        received = v[2] if len(v) > 2 and v[2] is not None else posted
        if mid in entries or any(
                timedelta(0) <= posted - ep <= SCREEN_WINDOW
                and any(_same_spread(s, a) for s in spreads for a in es)
                for ep, es in entries.values()):
            continue
        out.append((posted, received, spreads))
    return out


def _shared(inp: ReplayInput, events: list[ChannelEventRow], parsed: dict) -> Shared:
    """Duplicates and channel-level exit links, computed once for every book."""
    seen, dups, links = set(), set(), {}
    open_refs: list[OpenRef] = []
    prev = prev_session(inp.day)
    close_at, prev_close, prev_settle = close_time(inp.day), close_time(prev), settlement_time(prev)
    owners: dict[AlertKey, str | None] = {}     # entry key -> None (this day) or the owner code
    skipped: dict = {}
    end = settlement_time(inp.day)
    screens = _exit_screens(inp.screens, events, parsed)
    for ev in events:
        if ev.kind != "new":
            continue
        if (ev.channel, ev.message_id) in seen:
            dups.add(ev.id)
            continue
        seen.add((ev.channel, ev.message_id))
        n = j = 0
        for a in parsed[ev.id]:
            if isinstance(a, EntryAlert):
                key = alert_key(ev.channel, ev.message_id, ev.id, n)
                n += 1
                owners[key] = ("entry_next_session" if ev.read_at >= close_at else
                               "entry_prev_session" if ev.read_at < prev_close else None)
                try:
                    expiry = resolve_alert_expiry(a.expiry_rule, ev.posted_at, ev.read_at)
                except ValueError:
                    continue
                open_refs.append(OpenRef(key, a.underlying, a.right, a.short, a.long, expiry,
                                         ev.read_at))
                continue
            near = ([(ready, sp) for posted, ready, sp in screens
                     if abs(posted - ev.posted_at) <= SCREEN_WINDOW]
                    if a.scope == "generic" else [])
            named = [s for _, sp in near for s in sp] if a.scope == "generic" else None
            try:
                keys, inferred = link_exit(a, open_refs, ev.posted_at, named=named)
            except ValueError:          # malformed expiry (e.g. "2/30"): books log exit_unlinked
                keys, inferred = [], False
            # C1: a screenshot-linked exit acts once every screenshot it used was received
            act_at = None
            if a.scope == "generic" and keys:
                act_at = max([ev.read_at] + [ready for ready, sp in near
                                             if set(link_exit(a, open_refs, named=sp)[0]) & set(keys)])
            open_refs = [r for r in open_refs if r.key not in keys]
            # an exit belongs to the replay owning the entry it links to; unlinked and read
            # before the previous settlement time, it is the previous session's
            mine = tuple(k for k in keys if owners.get(k) is None)
            if not mine and keys:
                skipped[(ev.id, j)] = ("exit_next_session"
                                       if all(owners.get(k) == "entry_next_session" for k in keys)
                                       else "exit_prev_session")
            elif not keys and ev.read_at < prev_settle:
                skipped[(ev.id, j)] = "exit_prev_session"
            elif act_at is not None and act_at > end:
                skipped[(ev.id, j)] = "exit_next_session"   # knowable only after this replay
            links[(ev.id, j)] = (mine, inferred, act_at)
            j += 1
    return Shared(inp.day, inp.quotes, tuple(inp.calendar), settlement_time(inp.day),
                  frozenset(dups), links, close_at, prev_close, skipped)


def _fill_step(ctx: BookCtx, now: datetime) -> None:
    acct = ctx.account
    for oid in sorted(acct.working):
        if oid not in acct.working:
            continue
        order = acct.working[oid].order
        quotes = ctx.latest([l.symbol for l in order.legs], now)
        meta = ctx.meta[oid]
        if meta.mid_pending:
            probe = replace(order, limit=-PROBE if order.is_credit else PROBE)
            if try_fill(probe, now, quotes) is None:
                continue
            bid, ask = combo_quote(order.legs, quotes, credit=order.is_credit)
            acct.cancel(oid)
            order = replace(order, limit=(bid + ask) / 2)
            ctx.meta[order.id] = replace(meta, mid_pending=False)
            ctx.apply_fill(order, order.limit, now)
            continue
        price = try_fill(order, now, quotes)
        if price is not None:
            ctx.apply_fill(order, price, now)


def _settle(ctx: BookCtx, now: datetime, settlements: dict, day: date) -> None:
    acct = ctx.account
    for key in sorted(acct.positions):
        pos = acct.positions[key]
        if pos.expiry != day:
            continue
        # recorded settlements are PM values; an AM-settled SPX monthly stays unsettled
        value = None if pos.root == "SPX" else settlements.get(underlying(pos.root))
        t = ctx.trades[key]
        if value is None:
            t.reason = "unsettled"
            continue
        pnl = acct.settle(key, value, now)
        t.closed_at, t.reason, t.pnl = now, "settled", pnl - t.open_commission
        t.exit = round(pos.entry_credit - pnl / (100 * pos.qty), 6)


def _mark(ctx: BookCtx, now: datetime, pre_open: bool = False) -> None:
    """Before the open only the positions' last marks are refreshed: no ledger point and no
    day-record effect, so the day's first mark is at 09:30."""
    syms = [l.symbol for p in ctx.account.positions.values() for l in p.legs]
    quotes = ctx.latest(syms, now)
    if pre_open:
        ctx.account.refresh_marks(now, quotes)
    else:
        ctx.account.mark(now, quotes)


def _cents(x: float | None) -> float | None:
    return None if x is None else round(x, 2)


def _result(ctx: BookCtx, day: date) -> BookResult:
    """Recorded money figures (trade P&L, equity, day record) are rounded to the cent; the
    account keeps its own unrounded arithmetic."""
    acct = ctx.account
    trades = []
    open_marks, open_qty = {}, {}
    for t in sorted(ctx.trades.values(), key=lambda t: (t.opened_at, t.key)):
        if t.closed_at is None:          # still open: report at the last mark
            pos = acct.positions[t.key]
            cost = pos.last_cost if pos.last_cost is not None else pos.entry_credit
            pnl = (pos.entry_credit - cost) * 100 * pos.qty - t.open_commission
            open_marks[t.key], open_qty[t.key] = cost, pos.qty
            trades.append(TradeRecord(t.key, t.opened_at, t.entry, None, cost,
                                      t.reason or "open", _cents(pnl), t.inferred))
        else:
            trades.append(TradeRecord(t.key, t.opened_at, t.entry, t.closed_at, t.exit,
                                      t.reason, _cents(t.pnl), t.inferred))
    equity = [replace(p, equity=_cents(p.equity)) for p in acct.equity_ledger]
    d = acct.day_record(day)
    d = replace(d, e0=_cents(d.e0), worst_marked_loss=_cents(d.worst_marked_loss),
                worst_with_working=_cents(d.worst_with_working))
    return BookResult(acct.name, trades, equity, list(ctx.decisions), d, open_marks, open_qty)


def run_replay(inp: ReplayInput, books: list) -> dict[str, BookResult]:
    open_ = datetime.combine(inp.day, OPEN, ET)
    end = settlement_time(inp.day)
    events = sorted((e for e in inp.events if e.read_at <= end), key=lambda e: (e.read_at, e.id))
    start = min([open_] + [e.read_at.astimezone(ET).replace(microsecond=0) for e in events[:1]])
    parsed = {e.id: (parse(e.text) if e.kind != "delete" else []) for e in events}
    shared = _shared(inp, events, parsed)

    runs = []
    names = [b.account_name for b in books]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate account names: {names}")
    for book in books:
        acct = SimAccount(book.account_name, book.limits)
        acct.start_day(inp.prev_close.get(acct.name, float(book.limits.balance or 0.0)))
        runs.append((book, BookCtx(acct, shared)))

    i, now = 0, start
    while now <= end:
        # held R42 alerts are decided at 09:45, so they never need a pre-open tick; a pending
        # deferred (screenshot-linked) exit does, so overdue exits keep their time order
        if now < open_ and not any(ctx.account.working or ctx.account.positions or ctx.deferred
                                   for _, ctx in runs):
            nxt = events[i].read_at.astimezone(ET).replace(microsecond=0) if i < len(events) \
                else open_
            if nxt > now:
                now = min(nxt, open_)
                continue
        while i < len(events) and max(events[i].read_at, start) <= now:
            ev = events[i]
            at = max(ev.read_at, start).astimezone(ET)
            for book, ctx in runs:
                book.on_alert(ev, parsed[ev.id], at, ctx)
            i += 1
        for _, ctx in runs:
            _fill_step(ctx, now)
        for book, ctx in runs:
            book.on_tick(now, ctx)
        if now == end:
            for _, ctx in runs:
                _settle(ctx, now, inp.settlements, inp.day)
        if now.second == 0:
            for _, ctx in runs:
                if now >= open_ or ctx.account.positions:
                    _mark(ctx, now, pre_open=now < open_)
        now += timedelta(seconds=1)
    return {ctx.account.name: _result(ctx, inp.day) for _, ctx in runs}


# --- loading (the only I/O) ---------------------------------------------------------------
def _iso(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _aware(d: datetime) -> datetime:
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


def load_replay_input(store, channels_db: str, day: date,
                      channel: str | None = None) -> ReplayInput:
    if channel is None:
        from desk.books.settings import BooksSettings
        channel = BooksSettings.model_fields["FOLLOW_CHANNEL"].default
    lo = close_time(prev_session(day))     # entries read from the previous close are this day's
    hi = settlement_time(day)

    conn = sqlite3.connect(f"file:{channels_db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "select id, channel, message_id, kind, posted_at, text, read_at from channel_events"
            " where channel=? order by id", (channel,)).fetchall()
    finally:
        conn.close()
    events = [ChannelEventRow(r[0], r[1], r[2], r[3], _iso(r[4]), r[5], _iso(r[6])) for r in rows]
    events = sorted((e for e in events if lo <= e.read_at <= hi), key=lambda e: (e.read_at, e.id))

    q_lo = min([datetime.combine(day, time(9, 25), ET)] + [e.read_at for e in events[:1]])
    pad = timedelta(minutes=1)
    quotes = []
    # selected on OBSERVATION time: a quiet contract's quoteTime may predate the day
    for r in store.conn.execute(
            "select symbol, ts, bid, ask, last, seen_first, seen_last from quotes"
            " where seen_last >= ? and seen_first <= ? order by symbol, seen_first, ts",
            ((q_lo - pad).astimezone(timezone.utc).isoformat(),
             (hi + pad).astimezone(timezone.utc).isoformat())):
        first, last = _iso(r["seen_first"]), _iso(r["seen_last"])
        if r["bid"] is None or r["ask"] is None or last < q_lo or first > hi:
            continue
        quotes.append(Quote(r["symbol"], _iso(r["ts"]), float(r["bid"]), float(r["ask"]),
                            None if r["last"] is None else float(r["last"]), first, last))
    settlements = {r["underlying"]: float(r["value"]) for r in store.conn.execute(
        "select underlying, value from settlements where day=? order by underlying",
        (day.isoformat(),))}
    from desk.books.store import BooksStore
    try:        # unbound: works for any store with a .conn (the report's read-only handle too)
        reads = BooksStore.screen_reads(store, channel)
    except sqlite3.OperationalError:    # a books.db from before the screen_reads table
        reads = {}
    screens = {mid: (_aware(t), spreads, _aware(got)) for mid, (t, spreads, got) in reads.items()}
    return ReplayInput(day, events, ListQuoteSource(quotes), settlements, {},
                       tuple(load_events()), screens)
