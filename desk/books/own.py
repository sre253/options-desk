"""The desk's own strategy books. Pure logic, no I/O, no wall clock.

An own book ignores the channel stream and generates its entries from market data on its
ticks. Entries pass the governor (check_entry); exits are the desk's own: take profit, stop and a
time exit, checked every tick on live quotes. A take profit is priced at the mid and steps 0.05
toward the natural price every 60 s (as FollowBook.manage); stop and time exits close at the
natural price at once, as t1_disciplined's urgent exits. Trade keys: "{name}:{YYYYMMDD}:{n}", n the
entry's index that day.

RcFadeBook (spec 6.2, R53, R56): on XSP, after 09:45 ET in regular hours, evaluated once a
minute (second 0): the day's move from the open (extreme - open) is >= 0.25 x ATR(14), that
extreme was made within the last 30 min, and the price has since retraced >= 0.05 x ATR from it.
It fades the move with a 0-1 DTE credit spread.

The recorder observes the option chain about once a minute (CHAIN_FAST_S), so a chain leg is
live (seen within 5 s) only a few seconds per minute. A trigger found at second 0 therefore
fixes its strikes and expiry from that second's spot and waits up to the end of that minute
(second 59) for a leg-complete live quote; the credit, the governor and the order then use that
second. No live chain by then: no_live_chain, and the next minute evaluates afresh.

The spot is the live $XSP last (seen within 5 s). The day tracker takes only prints whose
exchange time is at/after 09:30:00 ET that day, stamped with that time, so the open is never a
pre-open row carrying the previous close.

A trigger is identified by its direction and the time its extreme was made. A trigger that
led to an entry is not traded again; a skipped or rejected trigger is re-evaluated each minute,
its decision logged once per distinct outcome.
"""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

from desk.books.calendar import early_close, next_session
from desk.books.costs import commission
from desk.books.followers import (EPS, FOLLOW_REPRICE, FOLLOW_STEP, MAX_AGE_S, BookCtx,
                                  DecisionRow, _Book, _ceil_cent, _Meta, close_legs,
                                  reprice_urgent, urgent_close)
from desk.books.governor import Proposal, check_entry
from desk.books.market import DayTracker, atr
from desk.books.model import is_live
from desk.books.schwab import index_symbol, occ_schwab, option_root
from desk.books.sim import CLOSE, ET, Leg, Order, is_regular_hours

ENTRY_DEADLINE = timedelta(minutes=10)
MIN_CREDIT = 0.10
CHAIN_WAIT = timedelta(seconds=59)      # a trigger waits for a live chain until second 59


def _floor_cent(x: float) -> float:
    return math.floor(round(x * 100, 6)) / 100


def _close_of(day: date) -> datetime:
    return datetime.combine(day, early_close(day) or CLOSE, ET)


class OwnBook(_Book):
    """Base of the desk's own books: no channel input, desk exits, governor-gated entries."""
    UNDERLYING = ""
    MAX_ENTRIES = 3

    def __init__(self, variant: str, *, name: str | None = None, tp_keep: float = 0.40,
                 stop_mult: float = 2.0, max_hold_min: int | None = 60, limits=None):
        super().__init__(variant, name=name, limits=limits)
        self.tp_keep, self.stop_mult, self.max_hold_min = tp_keep, stop_mult, max_hold_min

    # --- channel input: none --------------------------------------------------------
    def on_alert(self, event, parsed, now, ctx: BookCtx) -> list[Order]:
        return []

    # --- per-account state ----------------------------------------------------------
    @staticmethod
    def _state(ctx: BookCtx) -> dict:
        st = ctx.own
        if not st:
            st.update(tracker=DayTracker(), n=0, traded=set(), logged={}, pending=None)
        return st

    def _spot(self, now: datetime, ctx: BookCtx):
        """The live underlying quote at now (seen within 5 s, with a last), or None."""
        s = index_symbol(self.UNDERLYING)
        q = ctx.latest([s], now).get(s)
        if not is_live(q, now, MAX_AGE_S) or q.last is None:
            return None
        return q

    @staticmethod
    def _session_print(q, now: datetime) -> bool:
        """The quote's exchange time is in this ET day's session (at/after 09:30:00): a
        pre-open index row carries the previous close and must never seed the open."""
        ts, et = q.ts.astimezone(ET), now.astimezone(ET)
        return ts.date() == et.date() and ts.time() >= time(9, 30)

    def width(self) -> int:
        return 2 if self.variant == "10k" else 1

    def time_exit(self, expiry: date, opened_at: datetime) -> datetime:
        """min(15:45 ET on the expiry day (close - 15 min on an early close), entry + hold)."""
        at = _close_of(expiry) - timedelta(minutes=15)
        if self.max_hold_min is not None:
            at = min(at, opened_at + timedelta(minutes=self.max_hold_min))
        return at

    # --- ticks ----------------------------------------------------------------------
    def on_tick(self, now: datetime, ctx: BookCtx) -> list[Order]:
        st = self._state(ctx)
        q = self._spot(now, ctx)
        spot = None if q is None else q.last
        if q is not None and self._session_print(q, now):
            st["tracker"].update(q.ts, q.last)     # stamped with the exchange time (C1)
        out = super().on_tick(now, ctx)     # entry deadlines, then manage (exits)
        if now.second == 0:
            st["pending"] = None
            if spot is not None and is_regular_hours(now):
                cand = self.decide(now, spot, ctx)
                if cand is not None:
                    st["pending"] = (cand, now + CHAIN_WAIT)
        if st["pending"] is not None:
            cand, until = st["pending"]
            if not is_regular_hours(now):
                st["pending"] = None
            else:
                placed = self.propose(*cand, now, ctx, final=now >= until)
                if placed is not None:
                    st["pending"] = None
                    out += placed
        return out

    def decide(self, now: datetime, spot: float, ctx: BookCtx):
        """(signal, right, short, long, expiry) of this minute's trigger, or None."""
        raise NotImplementedError

    def _log_once(self, ctx: BookCtx, signal, now, key, accepted, reasons) -> None:
        logged = self._state(ctx)["logged"]
        if logged.get(signal) == (accepted, reasons):
            return
        logged[signal] = (accepted, reasons)
        ctx.decisions.append(DecisionRow(now, key, accepted, reasons))

    def _key(self, now: datetime, ctx: BookCtx) -> str:
        return f"{self.name}:{now.astimezone(ET):%Y%m%d}:{self._state(ctx)['n']}"

    def propose(self, signal, right: str, short: float, long: float, expiry: date,
                now: datetime, ctx: BookCtx, final: bool = True) -> list[Order] | None:
        """Frequency, chain, credit and governor checks; places the entry at the combo mid
        rounded down to the cent, with a 10 min deadline. None: no live chain yet and not
        `final` (try again next second)."""
        st = self._state(ctx)
        key = self._key(now, ctx)
        if st["n"] >= self.MAX_ENTRIES:
            self._log_once(ctx, signal, now, key, False, ("max_entries",))
            return []
        if ctx.account.positions or any(w.order.purpose == "open"
                                        for w in ctx.account.working.values()):
            self._log_once(ctx, signal, now, key, False, ("position_open",))
            return []
        root, _ = option_root(self.UNDERLYING, expiry)
        legs = [Leg(occ_schwab(root, expiry, right, short), "sell"),
                Leg(occ_schwab(root, expiry, right, long), "buy")]
        cq = ctx.fresh_combo(legs, now, credit=True)
        if cq is None:
            if not final:
                return None
            self._log_once(ctx, signal, now, key, False, ("no_live_chain",))
            return []
        limit = _floor_cent((cq[0] + cq[1]) / 2)
        if limit < MIN_CREDIT - EPS:
            self._log_once(ctx, signal, now, key, False, ("credit_too_small",))
            return []
        width = abs(long - short)
        collateral = (width - limit) * 100
        max_loss = collateral + 2 * commission(root, 1, 2)
        prop = Proposal(key, self.UNDERLYING, right, short, long, expiry, legs, max_loss,
                        collateral, expiry == now.astimezone(ET).date())
        acct = ctx.account
        syms = [l.symbol for p in acct.positions.values() for l in p.legs]
        decision = check_entry(acct, prop, now, ctx.latest(syms, now), list(ctx.shared.calendar),
                               ctx.losses_today())
        if decision.reasons:
            self._log_once(ctx, signal, now, key, False, decision.reasons)
            return []
        self._log_once(ctx, signal, now, key, True, ())
        st["n"] += 1
        st["traded"].add(signal)
        order = ctx.new_order(key, legs, limit, True, now, now + ENTRY_DEADLINE, "open")
        return [ctx.place(order, _Meta(key, "entry", now), max_loss, collateral)]

    # --- exits ----------------------------------------------------------------------
    def manage(self, now: datetime, ctx: BookCtx) -> list[Order]:
        """Stop and time exits close at the natural price at once and follow it every 10 s
        (urgent_close / reprice_urgent, as t1_disciplined); a take profit is priced at the mid
        and steps 0.05 toward natural every 60 s, and is replaced by a stop or time exit."""
        out: list[Order] = []
        for key in sorted(ctx.account.positions):
            pos = ctx.account.positions[key]
            wc = ctx.working_for(key, "close")
            if wc is not None and ctx.meta[wc.id].reason != "take_profit":
                out += reprice_urgent(wc, now, ctx)
                continue
            legs = close_legs(pos.legs)
            cq = ctx.fresh_combo(legs, now, credit=False)
            if cq is None:
                continue            # exits act on live quotes only
            cost = (cq[0] + cq[1]) / 2
            credit = pos.entry_credit
            urgent = None
            if cost >= self.stop_mult * credit - EPS:
                urgent = "stop"
            elif now >= self.time_exit(pos.expiry, ctx.trades[key].opened_at):
                urgent = "time_exit"
            if urgent is not None:
                if wc is not None:
                    ctx.account.cancel(wc.id)
                out += urgent_close(key, urgent, now, ctx)
            elif wc is not None:
                out += self._step(wc, now, ctx)
            elif cost <= (1 - self.tp_keep) * credit + EPS:
                order = ctx.new_order(key, legs, _ceil_cent(cost), False, now,
                                      ctx.shared.settle_at, "close")
                out.append(ctx.place(order, _Meta(key, "take_profit", now)))
        return out

    @staticmethod
    def _step(o: Order, now: datetime, ctx: BookCtx) -> list[Order]:
        """Every 60 s, 0.05 toward the natural debit (never past it)."""
        meta = ctx.meta[o.id]
        if now - meta.priced_at < FOLLOW_REPRICE:
            return []
        cq = ctx.fresh_combo(o.legs, now, credit=False)
        if cq is None:
            return []
        limit = min(round(o.limit + FOLLOW_STEP, 6), cq[1])
        if limit > o.limit + EPS:
            return [ctx.reprice(o, limit, now)]
        meta.priced_at = now
        return []


class RcFadeBook(OwnBook):
    """rc_fade: fade the day's move on XSP after its first turn (spec 6.2, R53)."""
    NAME = "rc_fade"
    UNDERLYING = "XSP"
    START = time(9, 45)
    MOVE_ATR = 0.25
    TURN_ATR = 0.05
    RECENT = timedelta(minutes=30)

    def __init__(self, variant: str, *, name: str = "rc_fade", tp_keep: float = 0.40,
                 stop_mult: float = 2.0, max_hold_min: int | None = 60, limits=None):
        super().__init__(variant, name=name, tp_keep=tp_keep, stop_mult=stop_mult,
                         max_hold_min=max_hold_min, limits=limits)

    @staticmethod
    def expiry(now: datetime) -> date:
        """0DTE before 13:00 ET (close - 3 h on an early close), else the next session."""
        et = now.astimezone(ET)
        cutoff = _close_of(et.date()) - timedelta(hours=3)
        return et.date() if et < cutoff else next_session(et.date())

    def entry_open(self, now: datetime) -> bool:
        """Rulings I1: a time-limited variant enters until 14:45 ET (close - 75 min), so its
        time exit (<= 15:45) is the same day; rc_fade_hold (held to settlement) enters 0DTE
        only, before the 0DTE cutoff."""
        et = now.astimezone(ET)
        close = _close_of(et.date())
        if self.max_hold_min is None:
            return et < close - timedelta(hours=3)
        return et <= close - timedelta(minutes=75)

    def _atr(self, ctx: BookCtx) -> float | None:
        st = self._state(ctx)
        if "atr" not in st:
            st["atr"] = atr(ctx.shared.daily.get(index_symbol(self.UNDERLYING), []), 14)
        return st["atr"]

    def decide(self, now: datetime, spot: float, ctx: BookCtx):
        et = now.astimezone(ET)
        if et.time() < self.START or not self.entry_open(now):
            return None
        a = self._atr(ctx)
        st = self._state(ctx)
        if a is None or a <= 0:
            if not st.get("no_atr_logged"):         # M3: once per day
                st["no_atr_logged"] = True
                ctx.log(now, self._key(now, ctx), "no_atr")
            return None
        tr = st["tracker"]
        if tr.open is None:
            return None
        recent = now - self.RECENT
        signals = []
        if (tr.high - tr.open >= self.MOVE_ATR * a - EPS and tr.high_at >= recent
                and tr.high - spot >= self.TURN_ATR * a - EPS):
            signals.append((tr.high_at, ("up", tr.high_at)))
        if (tr.open - tr.low >= self.MOVE_ATR * a - EPS and tr.low_at >= recent
                and spot - tr.low >= self.TURN_ATR * a - EPS):
            signals.append((tr.low_at, ("down", tr.low_at)))
        if not signals:
            return None
        signal = max(signals)[1]        # both: the more recent extreme
        if signal in self._state(ctx)["traded"]:
            return None
        w = self.width()
        expiry = self.expiry(now)
        if signal[0] == "up":           # bear call at the smallest strike >= spot
            short = float(math.ceil(spot - EPS))
            return signal, "C", short, short + w, expiry
        short = float(math.floor(spot + EPS))   # bull put at the largest strike <= spot
        return signal, "P", short, short - w, expiry
