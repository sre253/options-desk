"""The desk's own strategy books (rc_fade, premium). Pure logic, no I/O, no wall clock.

An own book ignores the channel stream and generates its entries from market data on its
ticks. Entries pass the governor (check_entry); exits are the desk's own: take profit, stop and a
time exit, checked every tick on live quotes. A take profit is priced at the mid and steps 0.05
toward the natural price every 60 s (as FollowBook.manage); stop and time exits close at the
natural price at once, as t1_disciplined's urgent exits. Trade keys: "{name}:{YYYYMMDD}:{n}", n the
entry's index that day.

RcFadeBook (spec 6.2, R53, R56): on one index (XSP by default; the pre-registered 10k accounts
trade SPX 10-wide, 1 contract, no per-trade or daily cap, as rc_follow - owner 2026-12-08), from
09:30 ET in regular hours (owner 2026-12-08; was 09:45), evaluated once a minute (second 0): the day's move from the open (extreme - open) is >= 0.25 x ATR(14), that
extreme was made within the last 30 min, and the price has since retraced >= 0.05 x ATR from it.
It fades the move with a 0-1 DTE credit spread.

The recorder observes the option chain about once a minute (CHAIN_FAST_S), so a chain leg is
live (seen within 5 s) only a few seconds per minute. A trigger found at second 0 therefore
fixes its strikes and expiry from that second's spot and waits up to the end of that minute
(second 59) for a leg-complete live quote; the credit, the governor and the order then use that
second. No live chain by then: no_live_chain, and the next minute evaluates afresh.

The spot is the live index last (seen within 5 s; $XSP, $SPX) or, for an ETF, the live quote mid
(SPY). Each product has its own day tracker. The day tracker takes only prints whose
exchange time is at/after 09:30:00 ET that day, stamped with that time, so the open is never a
pre-open row carrying the previous close.

A trigger is identified by its direction and the time its extreme was made. A trigger that
led to an entry is not traded again; a skipped or rejected trigger is re-evaluated each minute,
its decision logged once per distinct outcome.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from desk.books.account import Limits, parse_occ_schwab
from desk.books.calendar import early_close, is_session, next_session
from desk.books.costs import commission
from desk.books.followers import (EPS, FOLLOW_REPRICE, FOLLOW_STEP, MAX_AGE_S, BookCtx,
                                  DecisionRow, _Book, _ceil_cent, _Meta, close_legs,
                                  reprice_urgent, urgent_close)
from desk.books.governor import Proposal, check_entry, underlying
from desk.books.market import DayTracker, atr, expected_move, realised_vol, trend_of
from desk.books.model import is_live
from desk.books.recorder import INDEXES, STEP, settle_time, underlying_symbol
from desk.books.schwab import occ_schwab, option_root
from desk.books.sim import CLOSE, ET, Leg, Order, is_regular_hours
from desk.books.vol import RISK_FREE, delta, implied_vol, trading_year_fraction

ENTRY_DEADLINE = timedelta(minutes=10)
MIN_CREDIT = 0.10
CHAIN_WAIT = timedelta(seconds=59)      # a trigger waits for a live chain until second 59
# rc_fade on SPX (10k, owner 2026-12-08): $10k balance, no per-trade, daily or open-risk cap -
# rc_follow takes RC's SPX spreads uncapped; a 10-wide SPX spread risks up to ~$1,000.
SPX_FADE_LIMITS = Limits(10000, None, None, None)


def _floor_cent(x: float) -> float:
    return math.floor(round(x * 100, 6)) / 100


def _close_of(day: date) -> datetime:
    return datetime.combine(day, early_close(day) or CLOSE, ET)


@dataclass(frozen=True)
class Entry:
    """A fully specified entry: one order of one or two spreads (right, short, long) on one
    underlying and expiry. signal identifies the trigger for logging and re-entry."""
    signal: object
    underlying: str
    expiry: date
    spreads: tuple
    why: str = ""           # the decision's numbers, for the entry alert's "Why" line


class OwnBook(_Book):
    """Base of the desk's own books: no channel input, desk exits, governor-gated entries.

    Per product, every tick feeds that product's DayTracker; at second 0 `decide` may return a
    plan, which `attempt` then tries every second until second 59 (CHAIN_WAIT) for a live
    chain. The base `attempt` treats the plan as an Entry and calls `propose`."""
    UNDERLYING = ""
    PRODUCTS: tuple = ()
    MAX_ENTRIES = 3         # new entries per underlying per day

    def __init__(self, variant: str, *, name: str | None = None, tp_keep: float = 0.40,
                 stop_mult: float = 2.0, max_hold_min: int | None = 60, limits=None,
                 products: tuple | None = None):
        super().__init__(variant, name=name, limits=limits)
        self.tp_keep, self.stop_mult, self.max_hold_min = tp_keep, stop_mult, max_hold_min
        self.products = tuple(products) if products is not None else (
            self.PRODUCTS or (self.UNDERLYING,))

    # --- channel input: none --------------------------------------------------------
    def on_alert(self, event, parsed, now, ctx: BookCtx) -> list[Order]:
        return []

    # --- per-account state ----------------------------------------------------------
    def _state(self, ctx: BookCtx) -> dict:
        st = ctx.own
        if not st:
            st.update(trackers={u: DayTracker() for u in self.products}, n=0, traded=set(),
                      logged={}, pending={}, entered={}, why={}, entries={})
        return st

    @staticmethod
    def _spot(u: str, now: datetime, ctx: BookCtx):
        """(quote, spot) of the live underlying quote at now (seen within 5 s), or None. An
        index's spot is its last ($XSP); an ETF's is its quote mid (SPY has bid/ask)."""
        s = underlying_symbol(u)
        q = ctx.latest([s], now).get(s)
        if not is_live(q, now, MAX_AGE_S):
            return None
        if u in INDEXES:
            return None if q.last is None else (q, q.last)
        if q.bid <= 0 or q.ask < q.bid:
            return None
        return q, (q.bid + q.ask) / 2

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
        spots = {}
        for u in self.products:
            got = self._spot(u, now, ctx)
            if got is None:
                continue
            q, spots[u] = got
            if self._session_print(q, now):
                st["trackers"][u].update(q.ts, spots[u])    # stamped with the exchange time
        out = super().on_tick(now, ctx)     # entry deadlines, then manage (exits)
        pending = st["pending"]
        if now.second == 0:
            pending.clear()
            if is_regular_hours(now):
                for u in self.products:
                    if u not in spots:
                        self.no_spot(u, now, ctx)
                        continue
                    plan = self.decide(u, now, spots[u], ctx)
                    if plan is not None:
                        pending[u] = (plan, now + CHAIN_WAIT)
        for u in list(pending):
            plan, until = pending[u]
            if not is_regular_hours(now):
                del pending[u]
                continue
            placed = self.attempt(plan, now, ctx, final=now >= until)
            if placed is not None:
                del pending[u]
                out += placed
        return out

    def decide(self, u: str, now: datetime, spot: float, ctx: BookCtx):
        """This minute's plan for underlying u (for the base `attempt`: an Entry), or None."""
        raise NotImplementedError

    def attempt(self, plan, now: datetime, ctx: BookCtx, final: bool) -> list[Order] | None:
        return self.propose(plan, now, ctx, final)

    def no_spot(self, u: str, now: datetime, ctx: BookCtx) -> None:
        """Called at second 0 when u's spot is not live (rc_fade: nothing to log)."""

    def _log_once(self, ctx: BookCtx, signal, now, key, accepted, reasons) -> None:
        logged = self._state(ctx)["logged"]
        if logged.get(signal) == (accepted, reasons):
            return
        logged[signal] = (accepted, reasons)
        ctx.decisions.append(DecisionRow(now, key, accepted, reasons))

    def _key(self, now: datetime, ctx: BookCtx) -> str:
        return f"{self.name}:{now.astimezone(ET):%Y%m%d}:{self._state(ctx)['n']}"

    def _skip(self, signal, code: str, now: datetime, ctx: BookCtx) -> list[Order]:
        self._log_once(ctx, signal, now, self._key(now, ctx), False, (code,))
        return []

    @staticmethod
    def _busy(u: str, ctx: BookCtx) -> bool:
        """An open position or working entry on underlying u."""
        legs = [p.legs for p in ctx.account.positions.values()]
        legs += [w.order.legs for w in ctx.account.working.values() if w.order.purpose == "open"]
        return any(underlying(parse_occ_schwab(ls[0].symbol)[0]) == u for ls in legs)

    def propose(self, entry: Entry, now: datetime, ctx: BookCtx,
                final: bool = True) -> list[Order] | None:
        """Frequency, chain, credit and governor checks; places the entry (one order, all its
        spreads) at the combo mid rounded down to the cent, with a 10 min deadline. None: no
        live chain yet and not `final` (try again next second)."""
        st = self._state(ctx)
        key = self._key(now, ctx)
        u, expiry, signal = entry.underlying, entry.expiry, entry.signal
        if st["entered"].get(u, 0) >= self.MAX_ENTRIES:
            return self._skip(signal, "max_entries", now, ctx)
        if self._busy(u, ctx):
            return self._skip(signal, "position_open", now, ctx)
        root, _ = option_root(u, expiry)
        legs = [Leg(occ_schwab(root, expiry, right, k), side)
                for right, short, long in entry.spreads
                for k, side in ((short, "sell"), (long, "buy"))]
        cq = ctx.fresh_combo(legs, now, credit=True)
        if cq is None:
            if not final:
                return None
            return self._skip(signal, "no_live_chain", now, ctx)
        limit = _floor_cent((cq[0] + cq[1]) / 2)
        if limit < MIN_CREDIT - EPS:
            return self._skip(signal, "credit_too_small", now, ctx)
        if len(entry.spreads) > 1:      # an iron condor needs the floor on each side too
            for i in range(0, len(legs), 2):
                side = ctx.fresh_combo(legs[i:i + 2], now, credit=True)
                if _floor_cent((side[0] + side[1]) / 2) < MIN_CREDIT - EPS:
                    return self._skip(signal, "credit_too_small", now, ctx)
        width = max(abs(long - short) for _, short, long in entry.spreads)
        collateral = (width - limit) * 100      # an iron condor: only one side can lose
        max_loss = collateral + 2 * commission(root, 1, len(legs))
        (right, short, long), *also = entry.spreads
        prop = Proposal(key, u, right, short, long, expiry, legs, max_loss, collateral,
                        expiry == now.astimezone(ET).date(), tuple(also))
        acct = ctx.account
        syms = [l.symbol for p in acct.positions.values() for l in p.legs]
        decision = check_entry(acct, prop, now, ctx.latest(syms, now), list(ctx.shared.calendar),
                               ctx.losses_today())
        if decision.reasons:
            self._log_once(ctx, signal, now, key, False, decision.reasons)
            return []
        self._log_once(ctx, signal, now, key, True, ())
        st["n"] += 1
        st["entered"][u] = st["entered"].get(u, 0) + 1
        st["traded"].add(signal)
        order = ctx.new_order(key, legs, limit, True, now, now + ENTRY_DEADLINE, "open")
        # the accepted entry as the paper runner's alert shows it (desk.books.live)
        st["entries"][key] = dict(
            ts=now, underlying=u, expiry=expiry, spreads=tuple(entry.spreads),
            legs=tuple((l.symbol, l.side, l.qty) for l in legs), limit=limit,
            deadline=order.deadline, max_loss=round(max_loss, 2),
            collateral=round(collateral, 2), take_profit=_ceil_cent((1 - self.tp_keep) * limit),
            stop=round(self.stop_mult * limit, 2), time_exit=self.time_exit(expiry, now),
            why=entry.why)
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
    """rc_fade: fade the day's move on one index after its first turn (spec 6.2, R53).
    product "XSP" (width 2 on 10k, 1 on 1k) or "SPX" (width SPX_WIDTH, strikes on the 5-pt grid)."""
    NAME = "rc_fade"
    UNDERLYING = "XSP"
    START = time(9, 30)       # owner 2026-12-08: from the open (was 09:45)
    MOVE_ATR = 0.25
    TURN_ATR = 0.05
    RECENT = timedelta(minutes=30)
    SPX_WIDTH = 10          # RC's usual SPX spread width (owner 2026-12-08: apples to apples)

    def __init__(self, variant: str, *, name: str = "rc_fade", tp_keep: float = 0.40,
                 stop_mult: float = 2.0, max_hold_min: int | None = 60, limits=None,
                 product: str = "XSP", atr_days: int = 14):
        if product not in ("XSP", "SPX"):
            raise ValueError(f"rc_fade product {product!r}")
        self.atr_days = atr_days    # the ATR window; rc_fade_atr5: the last 5 sessions
        super().__init__(variant, name=name, tp_keep=tp_keep, stop_mult=stop_mult,
                         max_hold_min=max_hold_min, limits=limits, products=(product,))
        self.product = product

    def width(self) -> int:
        return self.SPX_WIDTH if self.product == "SPX" else super().width()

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
            st["atr"] = atr(ctx.shared.daily.get(underlying_symbol(self.product), []),
                            self.atr_days)
        return st["atr"]

    def decide(self, u: str, now: datetime, spot: float, ctx: BookCtx):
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
        tr = st["trackers"][u]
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
        w, step = self.width(), STEP[u]
        expiry = self.expiry(now)
        if signal[0] == "up":           # bear call at the smallest listed strike >= spot
            short = float(math.ceil(spot / step - EPS) * step)
            why = self._why("up", tr.high - tr.open, tr.high, tr.high_at, tr.high - spot,
                            tr.open, a, spot, f"short {short:g}C >= spot")
            return Entry(signal, u, expiry, (("C", short, short + w),), why)
        short = float(math.floor(spot / step + EPS) * step)   # bull put: largest strike <= spot
        why = self._why("down", tr.open - tr.low, tr.low, tr.low_at, spot - tr.low, tr.open, a,
                        spot, f"short {short:g}P <= spot")
        return Entry(signal, u, expiry, (("P", short, short - w),), why)

    def _why(self, side, move, extreme, extreme_at, retrace, open_, a, spot, strike) -> str:
        name = "high" if side == "up" else "low"
        n = "" if self.atr_days == 14 else str(self.atr_days)
        return (f"{side} move {move:.2f} from open {open_:.2f} = {move / a:.2f}x ATR{n} "
                f"{a:.2f} (>= {self.MOVE_ATR:.2f}); {name} {extreme:.2f} at "
                f"{extreme_at.astimezone(ET):%H:%M} ET, retraced {retrace:.2f} = "
                f"{retrace / a:.2f}x ATR (>= {self.TURN_ATR:.2f}); spot {spot:.2f}, {strike}")


# --- premium ------------------------------------------------------------------------------
MAX_DELTA = 0.20
SCAN = 40               # strikes tried outward from a bound (the recorded chain is spot +- 20)
SLOTS = [time(10 + i // 2, 30 * (i % 2)) for i in range(11)]    # 10:00, 10:30 ... 15:00 ET
RECORDED_EXPIRIES = 5   # the recorder's chain: the next 5 session expiries (recorder.CHAIN)
_WAIT = object()        # a needed quote is not live yet


def put_bound(spot: float, em: float, day_low: float) -> float:
    """Spec 6.2: the put short strike must be <= min(spot - EM, today's low)."""
    return min(spot - em, day_low)


def call_bound(spot: float, em: float, day_high: float) -> float:
    """Spec 6.2: the call short strike must be >= max(spot + EM, today's high)."""
    return max(spot + em, day_high)


def first_put_strike(bound: float, step: float) -> float:
    """The highest listed strike at or below the bound."""
    return math.floor(bound / step + EPS) * step


def first_call_strike(bound: float, step: float) -> float:
    """The lowest listed strike at or above the bound."""
    return math.ceil(bound / step - EPS) * step


def _prev_session(day: date) -> date:
    d = day - timedelta(days=1)
    while not is_session(d):
        d -= timedelta(days=1)
    return d


@dataclass(frozen=True)
class _Plan:
    """premium's second-0 decision: what is fixed before the chain is read."""
    signal: object
    underlying: str
    expiry: date
    side: str | None        # trend_of: "bull" (bull put), "bear" (bear call), None (condor)
    rv: float


class PremiumBook(OwnBook):
    """premium: selective premium selling, spec 6.2 approach B, R54, R56.

    Evaluated at 10:00, 10:30 ... 15:00 ET (regular hours) on XSP and SPY:
    - expiry: the farthest recorded expiry (the next 5 session days, today included) with
      1 <= (expiry - today).days <= 7 whose life has no calendar event (after now, at or
      before its settlement); none: event_in_life (controller ruling I3);
    - side from trend_of(daily closes): bull -> bull put, bear -> bear call, none -> iron
      condor (both spreads in one 4-leg order: sell put, buy put, sell call, buy call);
    - ATM IV (mean of the ATM call's and put's IV, from their mids) >= iv_ratio x
      realised_vol(10) (iv_not_rich);
    - EM = expected_move (the ATM straddle mid) at that expiry; put short <= min(spot - EM,
      day low), call short >= max(spot + EM, day high); from the bound outward, the first
      strike with |delta| <= 0.20 from its own IV (no_eligible_strike); width 2 on 10k, 1 on
      1k; credit >= 0.10 (a condor: combined and on each side).
    Exits: take profit at 50% of the credit, stop at 2x, close by 15:30 ET (close - 30 min on
    an early close) on the session before expiry; a condor on its combined cost to close.
    At most 1 new position per underlying per day.

    Timing: the plan (expiry, side, event check, realised vol) is fixed at second 0; the
    chain-dependent parts (EM, IVs, deltas, strikes) are computed at the first second up to
    :59 at which the ATM call and put and every strike read are live, with that second's spot
    and day range, so option prices and spot are matched in time. No live chain by :59:
    no_live_chain.

    IV and delta use trading time (vol.trading_year_fraction, ruling I1), the clock of
    realised_vol's sqrt(252), so the IV/RV ratio does not drift with weekday or time of day.
    A slot whose spot is not live at second 0 logs no_spot.

    Assumption: SPY options are American; IV and delta use the same European Black-Scholes
    (vol.py) as XSP. Spot: $XSP last; SPY quote mid. Decisions are logged once per distinct
    outcome per underlying per day (signal = the underlying).
    """
    NAME = "premium"
    PRODUCTS = ("XSP", "SPY")
    MAX_ENTRIES = 1

    def __init__(self, variant: str, *, name: str = "premium", iv_ratio: float = 1.2,
                 products=("XSP", "SPY"), limits=None):
        super().__init__(variant, name=name, tp_keep=0.50, stop_mult=2.0, max_hold_min=None,
                         limits=limits, products=products)
        self.iv_ratio = iv_ratio

    @staticmethod
    def expiries(today: date) -> list[date]:
        """The recorded expiries (the next 5 session days, today included) with
        1 <= (expiry - today).days <= 7, farthest first."""
        days = [today if is_session(today) else next_session(today)]
        while len(days) < RECORDED_EXPIRIES:
            days.append(next_session(days[-1]))
        return sorted((d for d in days if 1 <= (d - today).days <= 7), reverse=True)

    @classmethod
    def expiry(cls, today: date) -> date | None:
        """The farthest recorded expiry within 1-7 DTE, events aside."""
        ok = cls.expiries(today)
        return ok[0] if ok else None

    @staticmethod
    def event_free(u: str, expiry: date, now: datetime, calendar) -> bool:
        """No calendar event after now and at or before the expiry's settlement."""
        settle = settle_time(u, expiry)
        return not any(now < datetime.combine(e.day, e.time_et, ET) <= settle for e in calendar)

    def no_spot(self, u: str, now: datetime, ctx: BookCtx) -> None:
        """M5: a slot whose spot is not live at second 0 is logged, not silently skipped."""
        et = now.astimezone(ET)
        if et.time().replace(microsecond=0) in SLOTS and \
                self._state(ctx)["entered"].get(u, 0) < self.MAX_ENTRIES:
            self._skip(u, "no_spot", now, ctx)

    def time_exit(self, expiry: date, opened_at: datetime) -> datetime:
        """15:30 ET on the session before expiry (close - 30 min on an early close)."""
        d = _prev_session(expiry)
        return min(datetime.combine(d, time(15, 30), ET), _close_of(d) - timedelta(minutes=30))

    def decide(self, u: str, now: datetime, spot: float, ctx: BookCtx):
        et = now.astimezone(ET)
        if et.time().replace(microsecond=0) not in SLOTS:
            return None
        st = self._state(ctx)
        if st["entered"].get(u, 0) >= self.MAX_ENTRIES or st["trackers"][u].low is None:
            return None
        closes = [b.close for b in ctx.shared.daily.get(underlying_symbol(u), [])]
        rv = realised_vol(closes, 10)
        if rv is None or rv <= 0:
            self._skip(u, "no_realised_vol", now, ctx)
            return None
        candidates = self.expiries(et.date())
        if not candidates:
            self._skip(u, "no_expiry", now, ctx)
            return None
        # controller ruling I3 (2026-12-03): the farthest event-free expiry within 1-7 DTE
        free = [d for d in candidates if self.event_free(u, d, now, ctx.shared.calendar)]
        if not free:
            self._skip(u, "event_in_life", now, ctx)
            return None
        expiry = free[0]
        return _Plan(u, u, expiry, trend_of(closes), rv)

    def attempt(self, plan: _Plan, now: datetime, ctx: BookCtx,
                final: bool) -> list[Order] | None:
        wait = (lambda: self._skip(plan.signal, "no_live_chain", now, ctx)) if final \
            else (lambda: None)
        u, expiry = plan.underlying, plan.expiry
        got = self._spot(u, now, ctx)
        if got is None:
            return wait()
        spot = got[1]
        tr = self._state(ctx)["trackers"][u]
        root, _ = option_root(u, expiry)
        step = STEP[u]
        tau = trading_year_fraction(now, expiry, u)
        if tau <= 0:
            return self._skip(plan.signal, "expired", now, ctx)
        atm = round(spot / step) * step
        quotes = ctx.latest([occ_schwab(root, expiry, r, atm) for r in ("C", "P")], now)
        em = expected_move(quotes, spot, root, expiry, step, now)
        if em is None:
            return wait()
        ivs = [implied_vol((q.bid + q.ask) / 2, r, spot, atm, tau, RISK_FREE)
               for r, q in (("C", quotes[occ_schwab(root, expiry, "C", atm)]),
                            ("P", quotes[occ_schwab(root, expiry, "P", atm)]))]
        if None in ivs:
            return self._skip(plan.signal, "no_atm_iv", now, ctx)
        atm_iv = sum(ivs) / 2
        if atm_iv < self.iv_ratio * plan.rv - EPS:
            return self._skip(plan.signal, "iv_not_rich", now, ctx)
        w = self.width() * step
        rights = {"bull": ("P",), "bear": ("C",), None: ("P", "C")}[plan.side]
        spreads, bounds = [], {}
        for right in rights:
            bound = (put_bound(spot, em, tr.low) if right == "P"
                     else call_bound(spot, em, tr.high))
            k = self._scan(right, bound, spot, root, expiry, step, tau, now, ctx)
            if k is _WAIT:
                return wait()
            if k is None:
                return self._skip(plan.signal, "no_eligible_strike", now, ctx)
            bounds[right] = bound
            spreads.append((right, float(k), float(k - w if right == "P" else k + w)))
        why = self._why(atm_iv / plan.rv, plan.side, spot, em, tr.low, tr.high, bounds, spreads)
        placed = self.propose(Entry(plan.signal, u, expiry, tuple(spreads), why), now, ctx,
                              final)
        if placed:
            self._state(ctx)["why"][placed[0].ref] = dict(
                iv_ratio=atm_iv / plan.rv, trend=plan.side, spot=spot, em=em,
                day_low=tr.low, day_high=tr.high, bound=bounds.get("P", bounds.get("C")),
                bounds=bounds, shorts={r: k for r, k, _ in spreads})
        return placed

    def _why(self, ratio, side, spot, em, low, high, bounds, spreads) -> str:
        """Spec 6.7's Why line: 'IV 1.35x realised, trend up; spot 686.2, EM 12.8 -> put bound
        min(673.4, day low 682.0) = 673.4; 673 <= 673.4'."""
        trend = {"bull": "up", "bear": "down", None: "none"}[side]
        parts = [f"IV {ratio:.2f}x realised (>= {self.iv_ratio:.2f}), trend {trend}; "
                 f"spot {spot:.1f}, EM {em:.1f}"]
        for right, k, _ in spreads:
            b = bounds[right]
            if right == "P":
                parts.append(f"put bound min({spot - em:.1f}, day low {low:.1f}) = {b:.1f}; "
                             f"{k:g} <= {b:.1f}")
            else:
                parts.append(f"call bound max({spot + em:.1f}, day high {high:.1f}) = {b:.1f}; "
                             f"{k:g} >= {b:.1f}")
        return " -> ".join(parts[:2]) + "".join(f"; {p}" for p in parts[2:])

    @staticmethod
    def _scan(right: str, bound: float, spot: float, root: str, expiry: date, step: float,
              tau: float, now: datetime, ctx: BookCtx):
        """The first strike from the bound outward with |delta| <= 0.20 from its own IV (mid);
        None when the recorded chain runs out; _WAIT when a strike's quote is not live. A
        strike whose IV cannot be solved (a sub-cent price) is not eligible."""
        k0 = first_put_strike(bound, step) if right == "P" else first_call_strike(bound, step)
        sgn = -1 if right == "P" else 1
        ks = [k0 + sgn * i * step for i in range(SCAN) if k0 + sgn * i * step > 0]
        syms = {k: occ_schwab(root, expiry, right, k) for k in ks}
        quotes = ctx.latest(list(syms.values()), now)
        for k in ks:
            q = quotes.get(syms[k])
            if q is None:
                return None
            if not is_live(q, now, MAX_AGE_S) or q.ask < q.bid:
                return _WAIT
            iv = implied_vol((q.bid + q.ask) / 2, right, spot, k, tau, RISK_FREE)
            if iv is None:
                continue
            if abs(delta(right, spot, k, tau, RISK_FREE, iv)) <= MAX_DELTA + EPS:
                return k
        return None
