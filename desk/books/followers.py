"""Follow and disciplined paper books (t1_follow/t1_disciplined for OptionT1, rc_follow/
rc_disciplined for RC). Pure logic, no I/O, no wall clock.

A book sees only its own account (through a BookCtx) and the shared read-only replay inputs.
Position refs are AlertKeys: "{channel}:{message_id}:{event_id}:{n}", n = the entry's index
among the entries of its message.

Follow books (owner ruling 2026-12-06, replacing R50's market entry): an entry with a credit is a
credit limit at exactly the alert's credit, working FOLLOW_ENTRY_WAIT (5 min) from the decision
and filling at that limit when the combo midpoint reaches it (owner ruling 2026-12-06: follow
limits fill at the midpoint, not the natural price). Unfilled, the book looks at the
market once (the first leg-complete live quote at or after the deadline, within LOOK_WAIT): a
natural credit within TAKE_TOLERANCE of the posted credit fills there
(filled_at_market_after_wait), else the entry is skipped (entry_price_ran). A channel exit closes
at the market when that is worth more than EXIT_MARKET_PROFIT dollars, else it works a debit
limit at entry - EXIT_LIMIT_EDGE, filled when the combo midpoint reaches it, or until settled
(carried across days with its position, X4). A material edit of a still-working entry (any
channel book) cancels it and enters the edited alert afresh (edit_replaced_working).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from desk.alerts_rc import EntryAlert
from desk.books.account import VARIANTS, Limits, SimAccount, parse_occ_schwab
from desk.books.calendar import early_close
from desk.books.costs import commission
from desk.books.expiry import resolve_books_expiry
from desk.books.governor import Proposal, check_entry, event_exit_due, underlying
from desk.books.model import is_live
from desk.books.schwab import SUPPORTED_UNDERLYINGS, index_symbol, occ_schwab, option_root
from desk.books.sim import (CLOSE, ET, Leg, Order, combo_quote, entry_deadline,
                            executable_debit, held_until, is_regular_hours, legs_live,
                            settlement_time)

AlertKey = str

EPS = 1e-9
MAX_AGE_S = 5.0
EM_FRACTION = 0.01          # placeholder expected move (fraction of spot) until an implied-move source exists
TP_FRACTION = 0.60
STOP_MULTIPLE = 2.0
TP_WAIT = timedelta(seconds=60)
URGENT_REPRICE = timedelta(seconds=10)
FOLLOW_STEP = 0.05                      # the own books' take-profit step (own.py)
FOLLOW_REPRICE = timedelta(seconds=60)  # the own books' take-profit reprice interval (own.py)
ENTRY_WINDOW = timedelta(minutes=10)
FOLLOW_ENTRY_WAIT = timedelta(minutes=5)    # a follow entry's limit works this long
TAKE_TOLERANCE = 0.25           # after the wait: fill at the market if within this of posted
LOOK_WAIT = timedelta(seconds=60)   # the after-wait look gives up without a live quote by then
EXIT_MARKET_PROFIT = 10.0       # $: a follow channel exit closes at the market above this
EXIT_LIMIT_EDGE = 0.10          # else a debit limit at entry - this (+$10 per contract)
EXIT_RECHECK = timedelta(seconds=60)    # no fresh quote at the exit: re-check this long
ETFS = {"SPY", "QQQ", "IWM"}


def alert_key(channel: str, message_id: int, event_id: int, n: int) -> AlertKey:
    return f"{channel}:{message_id}:{event_id}:{n}"


@dataclass(frozen=True)
class TradeRecord:
    key: AlertKey
    opened_at: datetime
    entry: float
    closed_at: datetime | None
    exit: float | None
    reason: str
    pnl: float | None
    inferred_link: bool
    alert_price: float | None = None    # the alert's own credit (both books; None if absent)
    legs: tuple = ()        # the opening order's legs: (symbol, side, qty), for the live alerts
    # X4: a trade carried in from an earlier day: its P&L at that day's end (pnl stays the full
    # P&L since entry; the day's share is pnl - prev_pnl). None: entered in this replay.
    prev_pnl: float | None = None


@dataclass(frozen=True)
class DecisionRow:
    ts: datetime
    key: AlertKey
    accepted: bool
    reasons: tuple[str, ...]
    # price: an entry's limit (None: priced at the mid when live), the natural price of
    # filled_at_market_after_wait / entry_price_ran / exit_at_market, or an exit limit;
    # posted: what that price is measured against (the alert's credit, the mid at placement or
    # the entry credit). legs: (symbol, side, qty) of the opening order, for the live messages.
    price: float | None = None
    posted: float | None = None
    legs: tuple = ()
    # X5: the entry alert as parsed (underlying, right, short, long, expiry rule as written,
    # credit), on an entry's decision row and on its skip codes, for the live skip messages;
    # detail: "past" or "unreadable" on an unresolvable row
    alert: tuple = ()
    detail: str = ""


@dataclass
class _Trade:
    key: AlertKey
    opened_at: datetime
    entry: float
    open_commission: float
    side: tuple[str, str]           # (underlying, right) for losses_today
    closed_at: datetime | None = None
    exit: float | None = None
    reason: str | None = None
    pnl: float | None = None
    inferred: bool = False
    alert_price: float | None = None
    legs: tuple = ()
    prev_pnl: float | None = None   # carried in (X4): the trade's P&L at the previous day's end


@dataclass
class _Meta:
    key: AlertKey
    reason: str             # "entry" or the close reason
    priced_at: datetime
    mid_pending: bool = False
    window: int = 0             # R43 follower entry received out of hours: 1 receipt, 2 open
    fallback: datetime | None = None    # window-2 deadline (next regular open + 5 min)
    alert_price: float | None = None
    look: bool = False          # follow entry: at the deadline, one look at the market
    ref: float | None = None    # follow entry: the posted credit, or the mid at placement
    recheck_until: datetime | None = None   # follow exit limit placed without a fresh quote


@dataclass(frozen=True)
class Shared:
    """Read-only inputs every book sees identically."""
    day: date
    quotes: object                              # QuoteSource
    calendar: tuple
    settle_at: datetime
    duplicates: frozenset[int]                  # event ids of duplicate `new` events
    links: dict                                 # (event id, exit index) -> (keys, inferred, act_at)
    # Session ownership: an entry read in [prev_close, close_at) belongs to this day's replay;
    # an exit belongs to the replay owning the entry it links to. `skipped` holds the exits
    # (event id, exit index) another day owns -> exit_prev_session / exit_next_session.
    close_at: datetime | None = None            # this day's close (early close honoured)
    prev_close: datetime | None = None          # the previous session's close
    skipped: dict = field(default_factory=dict)
    daily: dict = field(default_factory=dict)  # symbol -> [DailyBar] before the day (own books)

    def entry_owner(self, read_at: datetime) -> str | None:
        """None: this day owns it; else the log code for the day that does."""
        if self.close_at is not None and read_at >= self.close_at:
            return "entry_next_session"
        if self.prev_close is not None and read_at < self.prev_close:
            return "entry_prev_session"
        return None


@dataclass
class BookCtx:
    account: SimAccount
    shared: Shared
    trades: dict[AlertKey, _Trade] = field(default_factory=dict)
    decisions: list[DecisionRow] = field(default_factory=list)
    meta: dict[str, _Meta] = field(default_factory=dict)
    slots: dict[tuple, AlertKey] = field(default_factory=dict)     # (channel, msg, n) -> latest key
    slot_alerts: dict[tuple, EntryAlert] = field(default_factory=dict)  # slot -> latest parsed entry
    alias: dict[AlertKey, AlertKey] = field(default_factory=dict)  # replaced key -> edit key
    pending_urgent: dict[AlertKey, str] = field(default_factory=dict)
    channel_exited: set[AlertKey] = field(default_factory=set)    # keys a channel exit linked
    held: dict[AlertKey, tuple] = field(default_factory=dict)     # R42: key -> (alert, event, decide_at)
    live_seen: set[str] = field(default_factory=set)              # window-1 orders that saw live quotes
    deferred: list[tuple] = field(default_factory=list)          # (act_at, keys, inferred), C1
    own: dict = field(default_factory=dict)                       # own books' per-day state
    carried_state: dict = field(default_factory=dict)             # X4: key -> carried book state
    seq: int = 0

    def latest(self, symbols, now: datetime) -> dict:
        return self.shared.quotes.latest(sorted(set(symbols)), now)

    def log(self, ts: datetime, key: AlertKey, code: str) -> None:
        self.decisions.append(DecisionRow(ts, key, False, (code,)))

    def resolve(self, key: AlertKey) -> AlertKey:
        while key in self.alias:
            key = self.alias[key]
        return key

    def place(self, order: Order, meta: _Meta, max_loss: float = 0.0,
              collateral: float = 0.0) -> Order:
        self.account.submit(order, max_loss, collateral)
        self.meta[order.id] = meta
        return order

    def new_order(self, key: AlertKey, legs: list[Leg], limit: float, is_credit: bool,
                  now: datetime, deadline: datetime, purpose: str,
                  any_hours: bool = False) -> Order:
        self.seq += 1
        return Order(f"{self.account.name}:{key}:{purpose}:{self.seq}", self.account.name,
                     legs, limit, is_credit, now, deadline, purpose, key, any_hours)

    def reprice(self, order: Order, limit: float, now: datetime) -> Order:
        """Cancel-replace at a new limit; the deadline is kept."""
        meta = self.meta[order.id]
        self.account.cancel(order.id)
        self.seq += 1
        new = replace(order, id=f"{self.account.name}:{order.ref}:{order.purpose}:{self.seq}",
                      limit=limit, created_at=now)
        return self.place(new, replace(meta, priced_at=now))

    def working_for(self, key: AlertKey, purpose: str) -> Order | None:
        for oid in sorted(self.account.working):
            o = self.account.working[oid].order
            if o.ref == key and o.purpose == purpose:
                return o
        return None

    def fresh_combo(self, legs: list[Leg], now: datetime, credit: bool):
        """(bid, ask) from quotes no older than MAX_AGE_S, or None."""
        quotes = self.latest([l.symbol for l in legs], now)
        for leg in legs:
            if not is_live(quotes.get(leg.symbol), now, MAX_AGE_S):
                return None
        cq = combo_quote(legs, quotes, credit=credit)
        if cq is None or cq[1] < cq[0]:
            return None
        return cq

    def fits_at(self, order: Order, price: float) -> bool:
        """Ruling (Task 5 fix I-2): a follow entry about to fill at a market price `price` (after
        its wait) must fit the cash at that price: collateral (width - price) x 100 plus its
        open fees, against the available cash excluding the order's own reservation (cancel it
        first). No balance: always."""
        cash = self.account.available_cash()
        if cash is None:
            return True
        parsed = [parse_occ_schwab(l.symbol) for l in order.legs]
        strikes = [p[3] for p in parsed]
        qty = order.legs[0].qty
        need = ((max(strikes) - min(strikes)) - price) * 100 * qty + commission(parsed[0][0], qty, 2)
        return need <= cash + EPS

    def apply_fill(self, order: Order, price: float, now: datetime) -> None:
        meta = self.meta[order.id]
        if order.purpose == "open":
            pos = self.account.open(order, price, now)
            right = parse_occ_schwab(order.legs[0].symbol)[2]
            self.trades[order.ref] = _Trade(order.ref, now, price,
                                            commission(pos.root, pos.qty, len(pos.legs)),
                                            (underlying(pos.root), right),
                                            alert_price=meta.alert_price,
                                            legs=tuple((l.symbol, l.side, l.qty)
                                                       for l in order.legs))
            if meta.window:
                self.log(now, order.ref, "filled_receipt_window" if meta.window == 1
                         else "filled_open_window")
            return
        pnl = self.account.close(order.ref, price, now, meta.reason)
        t = self.trades[order.ref]
        t.closed_at, t.exit, t.reason, t.pnl = now, price, meta.reason, pnl - t.open_commission
        self.pending_urgent.pop(order.ref, None)

    def losses_today(self) -> dict[tuple[str, str], int]:
        out: dict[tuple[str, str], int] = {}
        for t in self.trades.values():
            if t.closed_at is not None and t.pnl is not None and t.pnl < 0:
                out[t.side] = out.get(t.side, 0) + 1
        return out


def _material(a: EntryAlert) -> tuple:
    """What an edit must change to be a new decision: contract, strikes, credit, expiry."""
    return (a.underlying, a.right, a.short, a.long, a.credit, a.expiry_rule)


def close_legs(legs: list[Leg]) -> list[Leg]:
    return [Leg(l.symbol, "buy" if l.side == "sell" else "sell", l.qty) for l in legs]


def urgent_close(key: AlertKey, reason: str, now: datetime, ctx: BookCtx,
                 any_hours: bool = False) -> list[Order]:
    """An urgent close (stop, time, event, channel exit) at the natural debit, working until
    the settlement time; [] without fresh quotes on every leg (the caller retries)."""
    legs = close_legs(ctx.account.positions[key].legs)
    cq = ctx.fresh_combo(legs, now, credit=False)
    if cq is None:
        return []
    order = ctx.new_order(key, legs, cq[1], False, now, ctx.shared.settle_at, "close", any_hours)
    return [ctx.place(order, _Meta(key, reason, now))]


def reprice_urgent(wc: Order, now: datetime, ctx: BookCtx) -> list[Order]:
    """Every URGENT_REPRICE, move a working urgent close to the current natural debit."""
    meta = ctx.meta[wc.id]
    if now - meta.priced_at < URGENT_REPRICE:
        return []
    cq = ctx.fresh_combo(wc.legs, now, credit=False)
    if cq is not None and abs(cq[1] - wc.limit) > EPS:
        return [ctx.reprice(wc, cq[1], now)]
    if cq is not None:
        meta.priced_at = now
    return []


def _ceil_cent(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100


def _floor_cent(x: float) -> float:
    return math.floor(round(x * 100, 6)) / 100


def _legs_tuple(legs: list[Leg]) -> tuple:
    return tuple((l.symbol, l.side, l.qty) for l in legs)


class _Book:
    NAME = ""
    ANY_HOURS = False       # R43: orders may fill outside regular hours
    WAIT_THEN_LOOK = False  # follow entries: a limit (mid fill), then one market look
    WINDOW = ENTRY_WINDOW   # an entry's working time (R43's second window too)

    def __init__(self, variant: str, *, name: str | None = None, limits: Limits | None = None):
        self.variant = variant
        self.name = name or self.NAME
        self.limits = limits if limits is not None else VARIANTS[variant]

    @property
    def account_name(self) -> str:
        return f"{self.name}/{self.variant}"

    # --- alerts --------------------------------------------------------
    def on_alert(self, event, parsed, now: datetime, ctx: BookCtx) -> list[Order]:
        ek = alert_key(event.channel, event.message_id, event.id, 0)
        if event.kind == "delete":
            ctx.log(now, ek, "delete_logged")
            return []
        if event.kind == "new" and event.id in ctx.shared.duplicates:
            ctx.log(now, ek, "duplicate_ignored")
            return []
        entries = [a for a in parsed if isinstance(a, EntryAlert)]
        if event.kind == "edit":
            code = self._edit_owner(event, ctx)
            if code is not None:
                ctx.log(now, ek, code)
                return []
            return self._edit(event, parsed, entries, now, ctx, ek)
        out: list[Order] = []
        n = j = 0
        for a in parsed:
            if isinstance(a, EntryAlert):
                key = alert_key(event.channel, event.message_id, event.id, n)
                ctx.slots[(event.channel, event.message_id, n)] = key
                ctx.slot_alerts[(event.channel, event.message_id, n)] = a
                out += self._enter(key, a, event, now, ctx)
                n += 1
                continue
            keys, inferred, act_at = ctx.shared.links.get((event.id, j), ((), False, None))
            skip = ctx.shared.skipped.get((event.id, j))    # another day's replay owns it
            j += 1
            if skip:
                ctx.log(now, ek, skip)
                continue
            if not keys:
                ctx.log(now, ek, "exit_unlinked")
            if act_at is not None and act_at > now:
                # C1: linked through a later screenshot: acts when that screenshot is knowable
                ctx.deferred.append((act_at, keys, inferred))
                continue
            out += self._apply_exit(keys, inferred, now, ctx)
        return out

    def _apply_exit(self, keys, inferred, now, ctx: BookCtx) -> list[Order]:
        out: list[Order] = []
        for k in keys:
            ctx.channel_exited.update((k, ctx.resolve(k)))
            out += self._linked_exit(ctx.resolve(k), inferred, now, ctx)
        return out

    def _due_exits(self, now, ctx: BookCtx) -> list[Order]:
        """Deferred screenshot-linked exits whose acting time has come, in arrival order."""
        due = [d for d in ctx.deferred if d[0] <= now]
        if not due:
            return []
        ctx.deferred = [d for d in ctx.deferred if d[0] > now]
        out: list[Order] = []
        for _, keys, inferred in due:
            out += self._apply_exit(keys, inferred, now, ctx)
        return out

    @staticmethod
    def _edit_owner(event, ctx: BookCtx) -> str | None:
        """An edit belongs to the replay owning the original message, judged on the edit's
        posted_at (the original's post time). None: apply it here."""
        sh = ctx.shared
        if sh.prev_close is not None and event.posted_at < sh.prev_close:
            return "edit_prev_session"
        if sh.close_at is not None and event.posted_at >= sh.close_at:
            return "edit_next_session"
        if sh.close_at is not None and event.read_at >= sh.close_at:
            return "edit_after_close"   # an after-close edit cannot change this day's position
        return None

    def _edit(self, event, parsed, entries, now, ctx: BookCtx, ek) -> list[Order]:
        for _ in range(len(parsed) - len(entries)):     # exits in an edit are never applied
            ctx.log(now, ek, "edit_exit_ignored")
        if not parsed:
            ctx.log(now, ek, "edit_ignored")
            return []
        out: list[Order] = []
        for n, a in enumerate(entries):
            key = alert_key(event.channel, event.message_id, event.id, n)
            slot = (event.channel, event.message_id, n)
            prev = ctx.slots.get(slot)
            if prev is None or prev in ctx.trades or prev in ctx.channel_exited:
                ctx.log(now, key, "edit_ignored")
                continue
            # a cosmetic edit (same strikes, credit and expiry) never re-opens an alert, so it
            # cannot undo a governor rejection or revive an unfilled entry; it also leaves a
            # still-working entry as it is
            old = ctx.slot_alerts.get(slot)
            if old is not None and _material(old) == _material(a):
                ctx.log(now, key, "edit_ignored")
                continue
            working = ctx.working_for(prev, "open")
            if working is not None:     # amend: cancel and enter the edited alert afresh
                ctx.account.cancel(working.id)
                ctx.log(now, prev, "edit_replaced_working")
            ctx.slots[slot] = key
            ctx.slot_alerts[slot] = a
            ctx.alias[prev] = key
            ctx.held.pop(prev, None)    # a material edit replaces a held entry
            out += self._enter(key, a, event, now, ctx)
        return out

    def _next_session(self, key, event, now, ctx: BookCtx) -> bool:
        """Read at or after this day's close (or before the previous close): another day's
        replay owns it."""
        code = ctx.shared.entry_owner(event.read_at)
        if code is not None:
            ctx.log(now, key, code)
            return True
        return False

    def _enter(self, key, a: EntryAlert, event, now, ctx: BookCtx) -> list[Order]:
        if self._next_session(key, event, now, ctx):
            return []
        alert = (a.underlying, a.right, a.short, a.long, a.expiry_rule, a.credit)
        if a.underlying not in SUPPORTED_UNDERLYINGS:
            ctx.decisions.append(DecisionRow(now, key, False, ("unsupported_underlying",),
                                             alert=alert))
            return []
        try:
            # the rule is read on the posted time; receipt only rejects an expired contract;
            # a dated expiry on a weekend or holiday rolls to the next session (X5)
            expiry, written = resolve_books_expiry(a.expiry_rule, event.posted_at, event.read_at)
            root, _ = option_root(a.underlying, expiry, am="am_settled" in a.flags)
        except (ValueError, KeyError) as e:
            past = isinstance(e, ValueError) and ("past" in str(e) or "expired" in str(e))
            ctx.decisions.append(DecisionRow(now, key, False, ("unresolvable",), alert=alert,
                                             detail="past" if past else "unreadable"))
            return []
        if "credit_implausible" in a.flags:     # R37: the alert's numbers are suspect: skip
            ctx.decisions.append(DecisionRow(now, key, False, ("credit_implausible",),
                                             alert=alert))
            return []
        if written is not None:
            ctx.log(now, key, f"expiry_rolled:{written.isoformat()}->{expiry.isoformat()}")
        legs = [Leg(occ_schwab(root, expiry, a.right, a.short), "sell"),
                Leg(occ_schwab(root, expiry, a.right, a.long), "buy")]
        width = abs(a.long - a.short)
        mid = None
        if a.credit is not None:
            est = a.credit
        else:   # risk estimated at the current mid (else zero credit) until the limit is set
            cq = combo_quote(legs, ctx.latest([l.symbol for l in legs], now), credit=True)
            mid = (cq[0] + cq[1]) / 2 if cq else None
            est = mid if mid is not None else 0.0
        est = min(max(est, 0.0), width)
        collateral = (width - est) * 100
        max_loss = collateral + 2 * commission(root, 1, 2)
        prop = Proposal(key, a.underlying, a.right, a.short, a.long, expiry, legs, max_loss,
                        collateral, expiry == now.astimezone(ET).date())
        reasons = self.gate(prop, now, ctx)
        ctx.decisions.append(DecisionRow(now, key, not reasons, reasons, a.credit, None,
                                         _legs_tuple(legs), alert=alert))
        if reasons:
            return []
        deadline, fallback = self.entry_window(event, now)
        order = ctx.new_order(key, legs, a.credit if a.credit is not None else 0.0, True, now,
                              deadline, "open", self.ANY_HOURS)
        follow = self.WAIT_THEN_LOOK
        meta = _Meta(key, "entry", now, mid_pending=a.credit is None,
                     window=1 if fallback else 0, fallback=fallback, alert_price=a.credit,
                     look=follow,
                     ref=(a.credit if a.credit is not None else mid) if follow else None)
        return [ctx.place(order, meta, max_loss, collateral)]

    def entry_window(self, event, now) -> tuple[datetime, datetime | None]:
        """(deadline, window-2 deadline or None) of an entry decided at now."""
        raise NotImplementedError

    def gate(self, prop: Proposal, now, ctx: BookCtx) -> tuple[str, ...]:
        raise NotImplementedError

    def _linked_exit(self, key, inferred, now, ctx: BookCtx) -> list[Order]:
        if key in ctx.held:             # R42: exited before its 09:30 decision: never entered
            del ctx.held[key]
            ctx.log(now, key, "exited_before_decision")
            return []
        if key in ctx.account.positions:
            ctx.trades[key].inferred = inferred
            return self.channel_close(key, now, ctx)
        if key in ctx.trades:
            ctx.log(now, key, "exit_after_close_ignored")
            return []
        working = ctx.working_for(key, "open")
        if working is not None:
            ctx.account.cancel(working.id)
        ctx.log(now, key, "exit_no_position")
        return []

    def channel_close(self, key, now, ctx: BookCtx) -> list[Order]:
        raise NotImplementedError

    # --- ticks ---------------------------------------------------------
    def on_tick(self, now: datetime, ctx: BookCtx) -> list[Order]:
        due = self._due_exits(now, ctx)
        for oid in sorted(ctx.account.working):
            if oid not in ctx.account.working:
                continue
            o = ctx.account.working[oid].order
            if o.purpose != "open":
                continue
            meta = ctx.meta[oid]
            if meta.window == 1 and now <= o.deadline and oid not in ctx.live_seen:
                if legs_live(o, now, ctx.latest([l.symbol for l in o.legs], now)):
                    ctx.live_seen.add(oid)
            # a follow entry looks at the market from its deadline tick (its limit had that
            # tick's fill step); others expire after it
            if not (now >= o.deadline if meta.look else now > o.deadline):
                continue
            if (meta.window == 1 and oid not in ctx.live_seen and meta.fallback is not None
                    and meta.fallback > now):
                # R43: no leg-complete live quote at all in the receipt window (that
                # contract's market was shut): a second window at the next open + WINDOW
                w = ctx.account.working[oid]
                ctx.account.cancel(oid)
                start = max(meta.fallback - self.WINDOW, now)
                order = ctx.new_order(o.ref, o.legs, o.limit, o.is_credit, start,
                                      meta.fallback, "open", o.any_hours)
                ctx.place(order, replace(meta, priced_at=start, window=2, fallback=None),
                          w.max_loss, w.collateral)
                ctx.log(now, o.ref, "entry_second_window")
                continue
            if meta.look:
                self._look(o, meta, now, ctx)
                continue
            ctx.account.cancel(oid)
            ctx.log(now, o.ref, "entry_unfilled")
        return due + self.manage(now, ctx)

    def _look(self, o: Order, meta: _Meta, now: datetime, ctx: BookCtx) -> None:
        """A follow entry unfilled at its deadline: one look at the market, at the first tick
        with a leg-complete live quote (until deadline + LOOK_WAIT). A natural credit within
        TAKE_TOLERANCE of the posted credit (or the mid at placement) fills there; else the
        entry is skipped (entry_price_ran)."""
        cq = ctx.fresh_combo(o.legs, now, credit=True)
        if cq is None:
            if now > o.deadline + LOOK_WAIT:
                ctx.account.cancel(o.id)
                ctx.log(now, o.ref, "entry_unfilled")
            return
        ctx.account.cancel(o.id)    # from here on the cash excludes this order's reservation
        natural = round(cq[0], 6)
        ref = meta.ref if meta.ref is not None else round((cq[0] + cq[1]) / 2, 6)
        legs = _legs_tuple(o.legs)
        if natural < ref - TAKE_TOLERANCE - EPS:
            ctx.decisions.append(DecisionRow(now, o.ref, False, ("entry_price_ran",), natural,
                                             ref, legs))
            return
        if not ctx.fits_at(o, natural):
            ctx.log(now, o.ref, "unaffordable_at_fill")
            return
        ctx.decisions.append(DecisionRow(now, o.ref, False, ("filled_at_market_after_wait",),
                                         natural, ref, legs))
        ctx.meta[o.id] = replace(meta, look=False, mid_pending=False)
        ctx.apply_fill(replace(o, limit=natural), natural, now)

    def manage(self, now: datetime, ctx: BookCtx) -> list[Order]:
        return []


class FollowBook(_Book):
    """Copies every alert: 1 contract, no governor, no cap, exits only on the channel.

    Entry (owner ruling 2026-12-06): a credit limit at exactly the alert's credit, working
    FOLLOW_ENTRY_WAIT from the decision at any hour and filling at that limit when the combo
    midpoint reaches it (owner ruling 2026-12-06; the look below is a market order, at the
    natural credit). Unfilled, one look at the market (_Book._look): within
    TAKE_TOLERANCE of the posted credit it fills at the natural credit
    (filled_at_market_after_wait, subject to fits_at), else entry_price_ran. An alert without a
    credit fills at the mid of the first leg-complete live quote, else the same look against
    the mid at placement.

    Exit: a channel exit closes at the market (an urgent close, repriced every URGENT_REPRICE,
    reason channel_exit) when (entry - natural debit) x 100 x qty > EXIT_MARKET_PROFIT; else a
    debit limit at entry - EXIT_LIMIT_EDGE (reason channel_exit_limit), never repriced, filling
    at that limit when the combo midpoint reaches it, working to the position's settlement
    (carried across days with it; cancelled there). Placed without a fresh quote, the limit is
    re-checked each tick for EXIT_RECHECK and replaced by a market close at the first fresh
    quote worth more than EXIT_MARKET_PROFIT (the recheck does not carry to the next day)."""
    NAME = "t1_follow"
    ANY_HOURS = True        # R43: fills as and when the alerts appear, pre and after market too
    WAIT_THEN_LOOK = True
    WINDOW = FOLLOW_ENTRY_WAIT

    def entry_window(self, event, now):
        """Decision + 5 min at any hour; received outside regular hours, a second window at the
        next regular open + 5 min if the first never had a live quote on every leg."""
        if is_regular_hours(event.read_at):
            return now + self.WINDOW, None
        minutes = int(self.WINDOW.total_seconds() // 60)
        return now + self.WINDOW, entry_deadline(event.read_at, minutes=minutes)

    def gate(self, prop, now, ctx):
        if self.limits.balance is not None and not ctx.account.can_afford(prop.collateral):
            return ("unaffordable",)
        return ()

    @staticmethod
    def _profit(pos, debit: float) -> float:
        return round((pos.entry_credit - debit) * 100 * pos.qty, 6)

    def _market_exit(self, key, debit, now, ctx) -> list[Order]:
        pos = ctx.account.positions[key]
        out = urgent_close(key, "channel_exit", now, ctx, self.ANY_HOURS)
        if out:
            ctx.decisions.append(DecisionRow(now, key, False, ("exit_at_market",), debit,
                                             pos.entry_credit, _legs_tuple(pos.legs)))
        return out

    def channel_close(self, key, now, ctx):
        if ctx.working_for(key, "close") is not None:
            ctx.log(now, key, "exit_already_working")
            return []
        pos = ctx.account.positions[key]
        legs = close_legs(pos.legs)
        cq = ctx.fresh_combo(legs, now, credit=False)
        if cq is not None and self._profit(pos, cq[1]) > EXIT_MARKET_PROFIT:
            return self._market_exit(key, cq[1], now, ctx)
        limit = _floor_cent(pos.entry_credit - EXIT_LIMIT_EDGE)
        # works until filled or the position settles (carried across days until then, X4)
        order = ctx.new_order(key, legs, limit, False, now, settlement_time(pos.expiry), "close",
                              self.ANY_HOURS)
        meta = _Meta(key, "channel_exit_limit", now,
                     recheck_until=now + EXIT_RECHECK if cq is None else None)
        ctx.decisions.append(DecisionRow(now, key, False, ("exit_limit_working",), limit,
                                         pos.entry_credit, _legs_tuple(pos.legs)))
        return [ctx.place(order, meta)]

    def manage(self, now, ctx):
        out = []
        for oid in sorted(ctx.account.working):
            if oid not in ctx.account.working:
                continue
            o = ctx.account.working[oid].order
            if o.purpose != "close":
                continue
            meta = ctx.meta[oid]
            if meta.reason != "channel_exit_limit":
                out += reprice_urgent(o, now, ctx)
                continue
            if meta.recheck_until is None:
                continue
            if now > meta.recheck_until:
                meta.recheck_until = None
                continue
            cq = ctx.fresh_combo(o.legs, now, credit=False)
            if cq is not None and self._profit(ctx.account.positions[o.ref], cq[1]) \
                    > EXIT_MARKET_PROFIT:
                ctx.account.cancel(oid)
                out += self._market_exit(o.ref, cq[1], now, ctx)
        return out


class DisciplinedBook(_Book):
    """Same alerts through the governor, plus desk exits: 60% take profit, 2x stop, time and
    event exits, and channel exits at the natural price."""
    NAME = "t1_disciplined"

    # R42 (amended 2026-12-08): an entry received before 09:30 ET of a session (pre-open,
    # overnight, weekend) is held and decided at 09:30:00 ET with that as the governor's clock
    def _enter(self, key, a, event, now, ctx):
        if self._next_session(key, event, now, ctx):
            return []
        decide = held_until(now)
        if decide is not None and decide > now:
            ctx.held[key] = (a, event, decide)
            ctx.log(now, key, "held_until_open")
            return []
        return super()._enter(key, a, event, now, ctx)

    def _release(self, now, ctx) -> list[Order]:
        out = []
        for key in [k for k, (_, _, d) in ctx.held.items() if d <= now]:
            a, event, decide = ctx.held.pop(key)
            out += super()._enter(key, a, event, decide, ctx)
        return out

    def on_alert(self, event, parsed, now, ctx):
        return self._release(now, ctx) + super().on_alert(event, parsed, now, ctx)

    def on_tick(self, now, ctx):
        return self._release(now, ctx) + super().on_tick(now, ctx)

    def entry_window(self, event, now):
        return now + ENTRY_WINDOW, None     # decided at receipt (in hours) or at 09:30

    def gate(self, prop, now, ctx):
        acct = ctx.account
        syms = [l.symbol for p in acct.positions.values() for l in p.legs]
        decision = check_entry(acct, prop, now, ctx.latest(syms, now), list(ctx.shared.calendar),
                               ctx.losses_today())
        return decision.reasons

    def channel_close(self, key, now, ctx):
        tp = ctx.working_for(key, "close")
        if tp is not None and ctx.meta[tp.id].reason != "take_profit":
            ctx.log(now, key, "exit_already_working")
            return []
        if tp is not None:
            ctx.account.cancel(tp.id)
        ctx.pending_urgent[key] = "channel_exit"
        return self._urgent(key, "channel_exit", now, ctx)

    def _urgent(self, key, reason, now, ctx) -> list[Order]:
        return urgent_close(key, reason, now, ctx)

    def _cutoff(self, pos) -> datetime:
        close = datetime.combine(pos.expiry, early_close(pos.expiry) or CLOSE, ET)
        return close - timedelta(minutes=30 if underlying(pos.root) in ETFS else 15)

    def _spot(self, pos, now, ctx) -> float:
        und = underlying(pos.root)
        s = und if und in ETFS else index_symbol(und)
        q = ctx.latest([s], now).get(s)
        if not is_live(q, now, MAX_AGE_S) or q.last is None:
            return math.nan         # unknown spot: event_exit_due fails safe (exit)
        return q.last

    def manage(self, now, ctx):
        out = []
        for key in sorted(ctx.account.positions):
            pos = ctx.account.positions[key]
            wc = ctx.working_for(key, "close")
            tp = None
            if wc is not None:
                meta = ctx.meta[wc.id]
                if meta.reason == "take_profit":
                    if now - wc.created_at < TP_WAIT:
                        tp = wc             # an urgent exit may still replace it
                    else:
                        ctx.account.cancel(wc.id)   # unfilled after 60 s: re-evaluate
                else:
                    out += reprice_urgent(wc, now, ctx)
                    continue
            legs = close_legs(pos.legs)
            cq = ctx.fresh_combo(legs, now, credit=False)
            if cq is None:
                continue
            exe = executable_debit(cq[0], cq[1], 0.5)
            reason = ctx.pending_urgent.get(key)
            if reason is None:
                if exe >= STOP_MULTIPLE * pos.entry_credit - EPS:
                    reason = "stop"
                elif pos.expiry == now.astimezone(ET).date() and now >= self._cutoff(pos):
                    reason = "time_exit"
                else:
                    spot = self._spot(pos, now, ctx)
                    if event_exit_due(pos, now, list(ctx.shared.calendar), spot * EM_FRACTION,
                                      spot):
                        reason = "event_exit"
            if reason is not None:
                if tp is not None:
                    ctx.account.cancel(tp.id)
                out += self._urgent(key, reason, now, ctx)
            elif tp is None and exe <= TP_FRACTION * pos.entry_credit + EPS:
                order = ctx.new_order(key, legs, _ceil_cent(exe), False, now, now + TP_WAIT,
                                      "close")
                out.append(ctx.place(order, _Meta(key, "take_profit", now)))
        return out
