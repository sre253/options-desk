"""Deterministic one-day replay of a channel's alerts through paper books.

Pure logic except load_replay_input (reads books.db and channels.db, the latter read-only).
Clock: whole seconds from the earlier of 09:30 ET and the first alert's read_at to the settlement
time (close + 15 min). Alerts are applied at their read_at, before that second's tick (R43:
t1_follow acts on them at receipt at any hour, working a limit at the posted credit for 5 min
then looking at the market once; R42: t1_disciplined holds those received before
09:30 ET and decides them at the open). Before 09:30, seconds when no book has a working order or a
position are skipped to the next alert. Each tick: (1) try_fill every working
order, (2) each book's on_tick, (3) settlement at the settlement time, (4) a mark on whole minutes
(before 09:30 only refreshing an open position's last mark; no ledger point). Every book gets its own fresh account;
books share only read-only inputs.

Carry (X4, owner ruling 2026-12-06): positions open at a day's end are carried until exited or
expired. Each BookResult lists them as JSON-ready `carry` rows (position, trade, working close
order, book state, last mark and the trade's P&L then, prev_pnl); books.db keeps them in
book_carry and the next session's ReplayInput.carried restores them at its first tick at or after
the previous settlement time (a day's events read before then were that day's). Carried positions
are marked, risk-counted and settle as any other, keep their book's exit rules and their working
close (its deadline the position's own settlement), and a channel exit links to them (OpenRef);
they make no new entry or fill rows. The day's e0 is the balance plus their previous P&L. One
whose expiry is before the day settles at that expiry's recorded value (settled_late), else is
dropped (expired_unsettled). Before 09:30 the clock skips to the seconds at which a book could
act (_wake: a live quote on a working order's or position's leg, an order's own times, a pre-open
mark minute), with results identical to ticking every second.
"""
from __future__ import annotations

import logging
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol

from desk.alerts_rc import EntryAlert, OpenRef, _norm_symbol, link_exit, parse
from desk.books.account import DayRecord, EquityPoint, Position, SimAccount, parse_occ_schwab
from desk.books.calendar import early_close, is_session, load_events
from desk.books.expiry import resolve_books_expiry
from desk.books.followers import (LOOK_WAIT, MAX_AGE_S, TP_WAIT, AlertKey, BookCtx,
                                  DecisionRow, Shared, TradeRecord, _Meta, _Trade, alert_key)
from desk.books.governor import underlying
from desk.books.model import Quote, is_live
from desk.books.sim import CLOSE, ET, OPEN, Leg, combo_quote, settlement_time, try_fill

log = logging.getLogger(__name__)
CARRIED = "carried"     # _shared owner code of a carried position's key
# before the open, skip to the seconds at which a book could act (_wake); False: every second
# while any book has a working order or a position (the reference the tests compare against)
PREOPEN_EVENT_DRIVEN = True

__all__ = ["AlertKey", "BookResult", "ChannelEventRow", "DecisionRow", "ListQuoteSource",
           "QuoteSource", "ReplayInput", "SqliteQuoteSource", "TradeRecord", "load_replay_input",
           "caption_edits_as_new", "load_carry", "run_replay", "settlement_time"]

DAILY_SYMBOLS = ("$SPX", "$XSP", "SPY")    # daily bars for the own books (rc_fade, premium)
DAILY_BARS = 60
PROBE = 1e18     # limit that passes any price check: used to test only freshness and hours
SCREEN_WINDOW = timedelta(seconds=120)  # R51: a screenshot this close to a generic exit names it
CAPTION_EDIT_WINDOW = timedelta(minutes=5)  # a text-less post given its text by an edit (below)


def caption_edits_as_new(events: list[ChannelEventRow]) -> list[ChannelEventRow]:
    """RC sometimes posts a picture with no text and adds the alert text by an edit seconds
    later (2026-12-08: 2 entries missed). The channel reader stores no row for a text-less post,
    so the edit is the first row of its message. The first edit of a message with no `new` row,
    read within CAPTION_EDIT_WINDOW of the message's post time, is that message's `new` event.
    An edit of an older message (posted_at its original time) is never relabelled. Order kept."""
    has_new = {(e.channel, e.message_id) for e in events if e.kind == "new"}
    out = []
    for e in events:
        k = (e.channel, e.message_id)
        if (e.kind == "edit" and k not in has_new
                and timedelta(0) <= e.read_at - e.posted_at <= CAPTION_EDIT_WINDOW):
            e = replace(e, kind="new")
            has_new.add(k)
        out.append(e)
    return out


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
    # optional (replay falls back to per-second ticks): the earliest first observation time
    # strictly after `after` among `symbols`, or None
    def next_seen(self, symbols, after: datetime) -> datetime | None: ...


class ListQuoteSource:
    """In-memory quotes, bisect-indexed per symbol on first observation time."""

    def __init__(self, quotes: list[Quote]):
        by: dict[str, list[Quote]] = {}
        for q in quotes:
            by.setdefault(q.symbol, []).append(q)
        self._q = {s: sorted(v, key=lambda q: (q.first_seen, q.ts)) for s, v in by.items()}
        # UTC index: aware compares in one tz are the fast path of the bisects
        self._ts = {s: [q.first_seen.astimezone(timezone.utc) for q in v]
                    for s, v in self._q.items()}

    def latest(self, symbols, now: datetime) -> dict[str, Quote]:
        out = {}
        now = now.astimezone(timezone.utc)      # one tz for the bisect's compares
        for s in symbols:
            ts = self._ts.get(s)
            if not ts:
                continue
            i = bisect_right(ts, now)
            if i:
                out[s] = self._q[s][i - 1]
        return out

    def next_seen(self, symbols, after: datetime) -> datetime | None:
        return _next_seen(self._ts, symbols, after)

    def times(self, start: datetime, end: datetime) -> list[datetime]:
        return sorted({t for ts in self._ts.values() for t in ts if start <= t <= end})


def _next_seen(index: dict, symbols, after: datetime) -> datetime | None:
    after = after.astimezone(timezone.utc)
    got = []
    for s in symbols:
        ts = index.get(s) or ()
        i = bisect_right(ts, after)
        if i < len(ts):
            got.append(ts[i])
    return min(got, default=None)


def _is_option(symbol: str) -> bool:
    """A Schwab OCC option symbol ('SPXW  261204C07400000')."""
    return len(symbol) == 21 and symbol[6:12].isdigit() and symbol[12] in "CP"


class SqliteQuoteSource:
    """books.db quotes observed in [lo, hi], loaded per symbol on its first latest() and cached
    (the recorder writes ~1,400 chain symbols a minute; a replay needs only its legs and spots).
    Rows without bid/ask: an index or equity row (only `last`) reads bid = ask = last so its spot
    is readable; an option row is dropped (combos request option symbols only). The connection
    must stay open while the source is used."""

    _COLS = "symbol, ts, bid, ask, last, seen_first, seen_last"

    def __init__(self, conn, lo: datetime, hi: datetime):
        self._conn = conn
        self._lo, self._hi = lo, hi
        self._lo_s = lo.astimezone(timezone.utc).isoformat()
        self._hi_s = hi.astimezone(timezone.utc).isoformat()
        self._q: dict[str, list[Quote]] = {}
        self._ts: dict[str, list[datetime]] = {}

    def _row(self, r) -> Quote | None:
        sym, ts, bid, ask, last, first, seen = tuple(r)
        first, seen = _iso(first), _iso(seen)
        if seen < self._lo or first > self._hi:
            return None
        if bid is None or ask is None:
            if bid is not None or ask is not None or last is None or _is_option(sym):
                return None
            bid = ask = last
        return Quote(sym, _iso(ts), float(bid), float(ask),
                     None if last is None else float(last), first, seen)

    def _load(self, symbol: str) -> None:
        # selected on OBSERVATION time: a quiet contract's quoteTime may predate the day
        # symbol=? and seen_last>=? range-scans the (symbol, seen_last) index when it exists
        # (store.QUOTE_INDEX, built by scripts/build_quote_index.py); without it, quotes_key
        # still narrows to the symbol, only more slowly
        rows = self._conn.execute(
            f"select {self._COLS} from quotes where symbol = ? and seen_last >= ?"
            " and seen_first <= ?", (symbol, self._lo_s, self._hi_s))
        qs = [q for q in map(self._row, rows) if q is not None]
        qs.sort(key=lambda q: (q.first_seen, q.ts))
        self._q[symbol] = qs
        self._ts[symbol] = [q.first_seen for q in qs]

    def loaded(self) -> set[str]:
        return set(self._q)

    def latest(self, symbols, now: datetime) -> dict[str, Quote]:
        out = {}
        now = now.astimezone(timezone.utc)      # one tz for the bisect's compares
        for s in symbols:
            if s not in self._q:
                self._load(s)
            ts = self._ts[s]
            i = bisect_right(ts, now)
            if i:
                out[s] = self._q[s][i - 1]
        return out

    def next_seen(self, symbols, after: datetime) -> datetime | None:
        for s in symbols:
            if s not in self._q:
                self._load(s)
        return _next_seen(self._ts, symbols, after)

    def times(self, start: datetime, end: datetime) -> list[datetime]:
        """Observation start times in [start, end] of every symbol (one SQL query; loads
        nothing into the cache)."""
        out = set()
        for r in self._conn.execute(
                f"select {self._COLS} from quotes where seen_first <= ? and seen_last >= ?",
                (self._hi_s, self._lo_s)):
            q = self._row(r)
            if q is not None and start <= q.first_seen <= end:
                out.add(q.first_seen)
        return sorted(out)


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
    # daily bars before the day, oldest first: symbol -> [DailyBar] (own books; "$SPX", "$XSP", "SPY")
    daily: dict = field(default_factory=dict)
    # X4: account -> carry rows of the previous session (BookResult.carry, book_carry)
    carried: dict = field(default_factory=dict)
    # recorded settlements of the carried positions' expiries before the day: date -> values
    past_settlements: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BookResult:
    account: str
    trades: list[TradeRecord]
    equity: list[EquityPoint]
    decisions: list[DecisionRow]
    day: DayRecord
    open_marks: dict = field(default_factory=dict)  # AlertKey -> per-spread cost_to_close at the final mark (open trades)
    open_qty: dict = field(default_factory=dict)    # AlertKey -> contracts of each open trade
    entries: dict = field(default_factory=dict)     # own books: key -> the accepted entry (own.py)
    carry: list = field(default_factory=list)       # X4: rows of the positions open at the end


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


def _shared(inp: ReplayInput, events: list[ChannelEventRow], parsed: dict,
            carried_refs: list[OpenRef] = ()) -> Shared:
    """Duplicates and channel-level exit links, computed once for every book. carried_refs:
    the carried positions, open before the day's events; an exit linking one is this day's when
    read at or after the previous settlement time (before it, the previous day applied it)."""
    seen, dups, links = set(), set(), {}
    open_refs: list[OpenRef] = list(carried_refs)
    prev = prev_session(inp.day)
    close_at, prev_close, prev_settle = close_time(inp.day), close_time(prev), settlement_time(prev)
    # entry key -> None (this day), CARRIED, or the owner code
    owners: dict[AlertKey, str | None] = {r.key: CARRIED for r in carried_refs}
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
                    expiry, _ = resolve_books_expiry(a.expiry_rule, ev.posted_at, ev.read_at)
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
            mine = tuple(k for k in keys if owners.get(k) is None
                         or (owners.get(k) == CARRIED and ev.read_at >= prev_settle))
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
                  frozenset(dups), links, close_at, prev_close, skipped, dict(inp.daily))


def _fill_step(ctx: BookCtx, now: datetime) -> None:
    acct = ctx.account
    for oid in sorted(acct.working):
        if oid not in acct.working:
            continue
        order = acct.working[oid].order
        quotes = ctx.latest([l.symbol for l in order.legs], now)
        meta = ctx.meta[oid]
        if meta.mid_pending:
            # a no-credit alert is unpriced until every leg has a live quote observed >= 2 s
            # after submission; then the mid, which fills
            probe = replace(order, limit=-PROBE if order.is_credit else PROBE)
            if try_fill(probe, now, quotes) is None:
                continue
            bid, ask = combo_quote(order.legs, quotes, credit=order.is_credit)
            acct.cancel(oid)
            order = replace(order, limit=(bid + ask) / 2)
            ctx.meta[order.id] = replace(meta, mid_pending=False)
            ctx.apply_fill(order, order.limit, now)
            continue
        if meta.recheck_until is not None and now <= meta.recheck_until:
            continue    # a follow exit limit placed blind: FollowBook.manage decides first
        # every limit fills at its limit once the combo mid reaches it (owner ruling
        # 2026-12-06: follow entry and exit limits too)
        price = try_fill(order, now, quotes, f=0.5)
        if price is not None:
            ctx.apply_fill(order, price, now)


def _settle_value(pos, settlements: dict) -> float | None:
    """Recorded settlements are PM values; an AM-settled SPX monthly stays unsettled."""
    return None if pos.root == "SPX" else settlements.get(underlying(pos.root))


def _settle(ctx: BookCtx, now: datetime, settlements: dict, day: date) -> None:
    acct = ctx.account
    for key in sorted(acct.positions):
        pos = acct.positions[key]
        if pos.expiry != day:
            continue
        wc = ctx.working_for(key, "close")
        if wc is not None:      # a follow exit limit still working ends at settlement
            acct.cancel(wc.id)
            if ctx.meta[wc.id].reason == "channel_exit_limit":
                ctx.log(now, key, "exit_limit_cancelled")
        value = _settle_value(pos, settlements)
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
    trades, carry = [], []
    open_marks, open_qty = {}, {}
    for t in sorted(ctx.trades.values(), key=lambda t: (t.opened_at, t.key)):
        if t.closed_at is None and t.key in acct.positions:     # open: at the last mark
            pos = acct.positions[t.key]
            cost = pos.last_cost if pos.last_cost is not None else pos.entry_credit
            pnl = (pos.entry_credit - cost) * 100 * pos.qty - t.open_commission
            open_marks[t.key], open_qty[t.key] = cost, pos.qty
            trades.append(TradeRecord(t.key, t.opened_at, t.entry, None, cost,
                                      t.reason or "open", _cents(pnl), t.inferred,
                                      t.alert_price, t.legs, t.prev_pnl))
            carry.append(_carry_row(ctx, t, pos, _cents(pnl)))
        else:       # closed, or a carried position dropped unsettled (expired_unsettled)
            trades.append(TradeRecord(t.key, t.opened_at, t.entry, t.closed_at, t.exit,
                                      t.reason, _cents(t.pnl), t.inferred, t.alert_price,
                                      t.legs, t.prev_pnl))
    equity = [replace(p, equity=_cents(p.equity)) for p in acct.equity_ledger]
    d = acct.day_record(day)
    d = replace(d, e0=_cents(d.e0), worst_marked_loss=_cents(d.worst_marked_loss),
                worst_with_working=_cents(d.worst_with_working))
    return BookResult(acct.name, trades, equity, list(ctx.decisions), d, open_marks, open_qty,
                      dict(ctx.own.get("entries", {})), sorted(carry, key=lambda r: r["key"]))


# --- carry (X4) ----------------------------------------------------------------------------
def _utc(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).isoformat()


def _legs_json(legs) -> list:
    return [[l.symbol, l.side, l.qty] for l in legs]


def _carry_row(ctx: BookCtx, t, pos: Position, pnl: float | None) -> dict:
    """One open position as a JSON-ready book_carry row."""
    wc = ctx.working_for(t.key, "close")
    close = None
    if wc is not None:      # e.g. the follow exit limit; its recheck does not carry
        m = ctx.meta[wc.id]
        close = dict(purpose=wc.purpose, limit=wc.limit, is_credit=wc.is_credit,
                     reason=m.reason, deadline=_utc(wc.deadline), created_at=_utc(wc.created_at),
                     priced_at=_utc(m.priced_at), any_hours=wc.any_hours,
                     legs=_legs_json(wc.legs))
    book = dict(ctx.carried_state.get(t.key, {}))
    book.update(pending_urgent=ctx.pending_urgent.get(t.key),
                channel_exited=t.key in ctx.channel_exited)
    entry = ctx.own.get("entries", {}).get(t.key)
    if entry is not None:   # own books: the exit plan as accepted (their rules re-derive it)
        book["own"] = dict(take_profit=entry["take_profit"], stop=entry["stop"],
                           time_exit=_utc(entry["time_exit"]))
    return dict(key=t.key, legs=_legs_json(pos.legs), width=pos.width,
                entry_credit=pos.entry_credit, opened_at=_utc(pos.opened_at),
                expiry=pos.expiry.isoformat(), root=pos.root, style=pos.style, qty=pos.qty,
                last_cost=pos.last_cost,
                trade=dict(entry=t.entry, open_commission=t.open_commission, side=list(t.side),
                           alert_price=t.alert_price, legs=[list(l) for l in t.legs],
                           inferred=t.inferred),
                close=close, book=book, prev_pnl=pnl)


def _row_dropped(r: dict, day: date, past: dict) -> bool:
    """A carried row whose expiry is before the day with no recorded settlement."""
    expiry = date.fromisoformat(r["expiry"])
    if expiry >= day:
        return False
    return _settle_value(_position(r), past.get(expiry, {})) is None


def _position(r: dict) -> Position:
    return Position(r["key"], [Leg(s, side, q) for s, side, q in r["legs"]], r["width"],
                    r["entry_credit"], _iso(r["opened_at"]), date.fromisoformat(r["expiry"]),
                    r["root"], r["style"], r["qty"], r["last_cost"])


def _carried_refs(rows_by_account: dict) -> list[OpenRef]:
    """One OpenRef per carried two-leg spread (any account), unless a channel exit already
    linked it for every account holding it (channel_exited on each holder's row)."""
    rows, held, exited = {}, {}, {}
    for acct in sorted(rows_by_account):
        for r in rows_by_account[acct]:
            held[r["key"]] = held.get(r["key"], 0) + 1
            if r.get("book", {}).get("channel_exited"):
                exited[r["key"]] = exited.get(r["key"], 0) + 1
            if len(r["legs"]) == 2:
                rows.setdefault(r["key"], r)
    exited = {k for k, n in exited.items() if n == held[k]}
    refs = []
    for key, r in sorted(rows.items(), key=lambda kv: (kv[1]["opened_at"], kv[0])):
        if key in exited:
            continue
        sides = {side: parse_occ_schwab(sym) for sym, side, _ in r["legs"]}
        if set(sides) != {"sell", "buy"}:
            continue
        root, expiry, right, short = sides["sell"]
        refs.append(OpenRef(key, underlying(root), right, short, sides["buy"][3], expiry,
                            _iso(r["opened_at"])))
    return refs


def _restore(ctx: BookCtx, rows: list[dict], now: datetime, day: date, past: dict) -> None:
    """Re-open the carried positions in this day's account (before its first tick)."""
    acct = ctx.account
    for r in sorted(rows, key=lambda r: r["key"]):
        key, pos, tr = r["key"], _position(r), r["trade"]
        t = _Trade(key, pos.opened_at, tr["entry"], tr["open_commission"], tuple(tr["side"]),
                   inferred=tr["inferred"], alert_price=tr["alert_price"],
                   legs=tuple(tuple(l) for l in tr["legs"]), prev_pnl=r["prev_pnl"])
        ctx.trades[key] = t
        book = r.get("book", {})
        ctx.carried_state[key] = {k: v for k, v in book.items()
                                  if k not in ("pending_urgent", "channel_exited")}
        if book.get("channel_exited"):
            ctx.channel_exited.add(key)
        if pos.expiry < day:
            value = _settle_value(pos, past.get(pos.expiry, {}))
            if value is None:
                t.reason, t.exit, t.pnl = "expired_unsettled", pos.last_cost, r["prev_pnl"]
                ctx.log(now, key, "expired_unsettled")
                log.warning("carried position expired_unsettled, dropped: %s %s (expiry %s)",
                            acct.name, key, pos.expiry.isoformat())
                continue
            acct.positions[key] = pos
            acct.realised -= t.open_commission      # paid on the entry day: equity continues
            at = settlement_time(pos.expiry)
            pnl = acct.settle(key, value, at)
            t.closed_at, t.reason, t.pnl = at, "settled_late", pnl - t.open_commission
            t.exit = round(pos.entry_credit - pnl / (100 * pos.qty), 6)
            continue
        acct.positions[key] = pos
        acct.realised -= t.open_commission
        if book.get("pending_urgent"):
            ctx.pending_urgent[key] = book["pending_urgent"]
        c = r.get("close")
        if c is not None:
            legs = [Leg(s, side, q) for s, side, q in c["legs"]]
            order = ctx.new_order(key, legs, c["limit"], c["is_credit"], _iso(c["created_at"]),
                                  settlement_time(pos.expiry), "close", c["any_hours"])
            ctx.place(order, _Meta(key, c["reason"], _iso(c["priced_at"])))


def run_replay(inp: ReplayInput, books: list,
               until: datetime | None = None) -> dict[str, BookResult]:
    """until: stop after the tick at `until` (R55's live re-run to now). Every decision, fill,
    deferred exit and mark is then the full replay's up to `until`; open trades report at the
    last mark. Links and screenshots are computed as in the full replay, from the inputs given."""
    if until is not None and until.utcoffset() is None:
        raise ValueError(f"until must be timezone-aware, got naive {until.isoformat()}")
    open_ = datetime.combine(inp.day, OPEN, ET)
    end = settlement_time(inp.day)
    stop = end if until is None else min(end, until)
    events = caption_edits_as_new(sorted((e for e in inp.events if e.read_at <= end),
                                         key=lambda e: (e.read_at, e.id)))
    start = min([open_] + [e.read_at.astimezone(ET).replace(microsecond=0) for e in events[:1]])
    parsed = {e.id: (parse(e.text) if e.kind != "delete" else []) for e in events}
    names = [b.account_name for b in books]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate account names: {names}")
    carried = {n: list(inp.carried[n]) for n in names if inp.carried.get(n)}
    shared = _shared(inp, events, parsed, _carried_refs(carried))

    runs = []
    for book in books:
        acct = SimAccount(book.account_name, book.limits)
        rows = carried.get(acct.name, [])
        # carried: the day starts from the previous day's end (balance + carried P&L then)
        e0 = float(book.limits.balance or 0.0) + sum(
            r["prev_pnl"] or 0.0 for r in rows
            if not _row_dropped(r, inp.day, inp.past_settlements))
        acct.start_day(inp.prev_close.get(acct.name, e0))
        runs.append((book, BookCtx(acct, shared)))
    # restored at the first tick at/after the previous settlement (the previous replay's end)
    carry_at = max(start, settlement_time(prev_session(inp.day))) if carried else None

    i, now = 0, start
    while now <= stop:
        if carry_at is not None and now >= carry_at:
            for _, ctx in runs:
                if ctx.account.name in carried:
                    _restore(ctx, carried[ctx.account.name], now, inp.day, inp.past_settlements)
            carry_at = None
        # held R42 alerts are decided at 09:30, so they never need a pre-open tick; a pending
        # deferred (screenshot-linked) exit does, so overdue exits keep their time order
        busy = any(ctx.account.working or ctx.account.positions for _, ctx in runs)
        if now < open_ and not any(ctx.deferred for _, ctx in runs) \
                and (PREOPEN_EVENT_DRIVEN or not busy):
            nxt = events[i].read_at.astimezone(ET).replace(microsecond=0) if i < len(events) \
                else open_
            if carry_at is not None:
                nxt = min(nxt, carry_at)
            if busy:        # only the seconds at which a book could act (see _wake)
                nxt = min(nxt, _wake(runs, now, inp.quotes))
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
    if carry_at is not None:        # stopped before the previous settlement: restore anyway
        for _, ctx in runs:
            if ctx.account.name in carried:
                _restore(ctx, carried[ctx.account.name], stop, inp.day, inp.past_settlements)
    return {ctx.account.name: _result(ctx, inp.day) for _, ctx in runs}


def _ceil_s(t: datetime) -> datetime:
    t = t.astimezone(ET)
    return t.replace(microsecond=0) + (timedelta(seconds=1) if t.microsecond else timedelta(0))


def _wake(runs, now: datetime, quotes) -> datetime:
    """Before the open: the first whole second >= now at which a book with working orders or
    positions could act, so the seconds between are skipped with results identical to ticking
    each one. Every book action there needs either a live quote on a leg of a working order or
    position (fills, the follow look and recheck, exits, reprices) or a time of its own (an
    order's deadline and the look's give-up time, the R43 window, a take profit's 60 s, the
    recheck's end, a held decision) or a whole minute (pre-open marks of the positions). So:
    now while any such leg's quote is live; else the earliest of the next observation of such a
    leg, those times (each also + 1 s, for the "after the deadline" checks) and the next
    minute."""
    syms: set = set()
    times = []
    marks = False
    for _, ctx in runs:
        for w in ctx.account.working.values():
            o = w.order
            syms.update(l.symbol for l in o.legs)
            m = ctx.meta[o.id]
            times += [o.created_at + timedelta(seconds=2), o.created_at + TP_WAIT, o.deadline,
                      o.deadline + LOOK_WAIT]
            times += [t for t in (m.recheck_until, m.fallback) if t is not None]
        for p in ctx.account.positions.values():
            syms.update(l.symbol for l in p.legs)
            marks = True
        times += [d for _, _, d in ctx.held.values()]
    if syms:
        syms = sorted(syms)
        latest = quotes.latest(syms, now)
        if any(is_live(latest.get(s), now, MAX_AGE_S) for s in syms):
            return now
        nxt_seen = getattr(quotes, "next_seen", None)
        if nxt_seen is None:
            return now          # a source without next_seen: every second
        t = nxt_seen(syms, now)
        if t is not None:
            times.append(t)
    if marks:
        times.append(now.replace(second=0, microsecond=0) + timedelta(minutes=1))
    cands = [c for t in times for c in (_ceil_s(t), _ceil_s(t) + timedelta(seconds=1))
             if c >= now]
    return min(cands, default=now + timedelta(days=366))


# --- loading (the only I/O) ---------------------------------------------------------------
def _iso(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _aware(d: datetime) -> datetime:
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


def load_carry(store, day: date) -> tuple[dict, dict]:
    """(carried, past_settlements) for `day`: book_carry rows of the previous session (empty
    without the table or rows) and the recorded settlements of their expiries before `day`."""
    from desk.books.store import BooksStore
    try:        # unbound: works for any store with a .conn (the report's read-only handle too)
        carried = BooksStore.carry(store, prev_session(day))
    except sqlite3.OperationalError:    # a books.db from before the book_carry table
        return {}, {}
    past: dict = {}
    for d in sorted({r["expiry"] for rows in carried.values() for r in rows
                     if r["expiry"] < day.isoformat()}):
        past[date.fromisoformat(d)] = {r[0]: float(r[1]) for r in store.conn.execute(
            "select underlying, value from settlements where day=? order by underlying", (d,))}
    return carried, past


def load_replay_input(store, channels_db: str, day: date,
                      channel: str | None = None, carry: bool = True) -> ReplayInput:
    """carry: restore the previous session's book_carry rows (X4)."""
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
    events = caption_edits_as_new(sorted((e for e in events if lo <= e.read_at <= hi),
                                         key=lambda e: (e.read_at, e.id)))

    q_lo = min([datetime.combine(day, time(9, 25), ET)] + [e.read_at for e in events[:1]])
    quotes = SqliteQuoteSource(store.conn, q_lo, hi)    # lazy: store.conn must stay open
    settlements = {r["underlying"]: float(r["value"]) for r in store.conn.execute(
        "select underlying, value from settlements where day=? order by underlying",
        (day.isoformat(),))}
    from desk.books.store import BooksStore
    try:        # unbound: works for any store with a .conn (the report's read-only handle too)
        reads = BooksStore.screen_reads(store, channel)
    except sqlite3.OperationalError:    # a books.db from before the screen_reads table
        reads = {}
    screens = {mid: (_aware(t), spreads, _aware(got)) for mid, (t, spreads, got) in reads.items()}
    daily = {}
    for sym in DAILY_SYMBOLS:
        try:
            bars = BooksStore.daily_bars(store, sym, day, DAILY_BARS)
        except sqlite3.OperationalError:    # a books.db from before the daily_bars table
            bars = []
        if bars:
            daily[sym] = bars
    carried, past = load_carry(store, day) if carry else ({}, {})
    return ReplayInput(day, events, quotes, settlements, {},
                       tuple(load_events()), screens, daily, carried, past)
