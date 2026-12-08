"""rc_fade on synthetic days: XSP open 740.00, ATR(14) 8.0 (0.25 x ATR = 2.0, 0.05 x ATR = 0.40)."""
from datetime import date, datetime, time, timedelta

import pytest

from desk.books.account import SimAccount
from desk.books.calendar import Event
from desk.books.followers import BookCtx, Shared
from desk.books.model import DailyBar, Quote
from desk.books.own import RcFadeBook
from desk.books.replay import ListQuoteSource, ReplayInput, _fill_step, run_replay, \
    settlement_time
from desk.books.schwab import occ_schwab
from desk.books.sim import ET

DAY = date(2026, 12, 4)         # Friday; next session Mon Dec 7
NEXT = date(2026, 12, 7)
SPOT = "$XSP"
def sessions_from(start: date, n: int) -> list[date]:
    from desk.books.calendar import is_session
    out, d = [], start
    while len(out) < n:
        if is_session(d):
            out.append(d)
        d += timedelta(days=1)
    return out


BARS = [DailyBar(d, 100, 104, 96, 100) for d in sessions_from(date(2026, 11, 2), 15)]


def at(h, m, s=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


def xsp_path(points, day=DAY):
    """$XSP prints every second, linear between (time, price) points, flat after the last
    until 16:00 (one spanning quote)."""
    out = []
    for (t0, p0), (t1, p1) in zip(points[:-1], points[1:]):
        n = int((t1 - t0).total_seconds())
        for k in range(n):
            p = round(p0 + (p1 - p0) * k / n, 6)
            t = t0 + timedelta(seconds=k)
            out.append(Quote(SPOT, t, p, p, last=p))
    t, p = points[-1]
    out.append(Quote(SPOT, t, p, p, last=p, seen_first=t,
                     seen_last=datetime.combine(day, time(16, 0), ET)))
    return out


def leg(expiry, right, strike, bid, ask, t0, t1):
    return Quote(occ_schwab("XSP", expiry, right, strike), t0, bid, ask, seen_first=t0,
                 seen_last=t1)


def chain(expiry, t0, t1, slope=0.25, half=0.05):
    """Every strike 730..755, both rights. Call mid(k) = 1.05 - slope x (k - 742), put mid(k) =
    1.05 - slope x (738 - k) (floored at 0.05), each quoted mid -/+ half. A 2-wide spread off
    the 742C or 738P short is then (0.40, 0.60) at the default slope, mid 0.50; 1-wide 0.25."""
    out = []
    for k in range(730, 756):
        for right, d in (("C", k - 742), ("P", 738 - k)):
            m = max(round(1.05 - slope * d, 6), 0.05)
            out.append(leg(expiry, right, k, round(m - half, 6), round(m + half, 6), t0, t1))
    return out


OPEN = at(9, 30)
CLOSE = at(16, 15)

UP_TURN = [(OPEN, 740.00), (at(9, 45), 740.00), (at(10, 20), 742.10), (at(10, 25), 741.70)]


def shared(quotes, day=DAY, calendar=(), daily=None):
    return Shared(day, ListQuoteSource(quotes), tuple(calendar), settlement_time(day),
                  frozenset(), {}, daily={SPOT: BARS} if daily is None else daily)


def drive(book, quotes, t0, t1, day=DAY, calendar=(), ctx=None):
    """The replay's per-second loop for one book (fills, then on_tick)."""
    if ctx is None:
        ctx = BookCtx(SimAccount(book.account_name, book.limits), shared(quotes, day, calendar))
        ctx.account.start_day(float(book.limits.balance))
    orders, now = [], t0
    while now <= t1:
        _fill_step(ctx, now)
        orders += [(now, o) for o in book.on_tick(now, ctx)]
        now += timedelta(seconds=1)
    return ctx, orders


def opens(orders):
    return [(t, o) for t, o in orders if o.purpose == "open"]


def closes(orders):
    return [(t, o) for t, o in orders if o.purpose == "close"]


def strikes(o):
    return [(l.symbol[12], int(l.symbol[13:]) / 1000, l.side) for l in o.legs]


def codes(ctx):
    return [(d.ts, d.reasons) for d in ctx.decisions if not d.accepted]


# --- trigger ---------------------------------------------------------------------------------
def test_first_turn_after_an_up_move_proposes_a_bear_call_0dte():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 26))
    [(t, o)] = opens(orders)
    assert t == at(10, 25)
    assert strikes(o) == [("C", 742.0, "sell"), ("C", 744.0, "buy")]
    assert o.legs[0].symbol == occ_schwab("XSP", DAY, "C", 742)
    assert o.limit == pytest.approx(0.50) and o.is_credit
    assert o.deadline == at(10, 35)
    assert o.ref == "rc_fade:20261204:0"
    [d] = [d for d in ctx.decisions if d.accepted]
    assert (d.ts, d.key) == (at(10, 25), "rc_fade:20261204:0")


def test_1k_uses_width_1():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    _, orders = drive(RcFadeBook("1k"), quotes, OPEN, at(10, 26))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("C", 742.0, "sell"), ("C", 743.0, "buy")]


def test_down_move_fades_with_a_bull_put():
    path = [(OPEN, 740.00), (at(9, 45), 740.00), (at(10, 20), 737.90), (at(10, 25), 738.30)]
    _, orders = drive(RcFadeBook("10k"), xsp_path(path) + chain(DAY, OPEN, CLOSE), OPEN,
                      at(10, 26))
    [(t, o)] = opens(orders)
    assert t == at(10, 25)
    assert strikes(o) == [("P", 738.0, "sell"), ("P", 736.0, "buy")]


def test_retrace_of_039_gives_no_trade():
    path = UP_TURN[:-1] + [(at(10, 25), 741.71)]
    ctx, orders = drive(RcFadeBook("10k"), xsp_path(path) + chain(DAY, OPEN, CLOSE), OPEN,
                        at(10, 40))
    assert opens(orders) == [] and ctx.decisions == []


def test_small_move_gives_no_trade():
    path = [(OPEN, 740.00), (at(10, 20), 741.90), (at(10, 25), 741.40)]   # 1.90 < 2.0
    ctx, orders = drive(RcFadeBook("10k"), xsp_path(path) + chain(DAY, OPEN, CLOSE), OPEN,
                        at(10, 40))
    assert opens(orders) == []


def test_extreme_older_than_30_min_gives_no_trade():
    # the high at 10:20, the retrace reaching 0.40 only at 10:51
    path = UP_TURN[:-1] + [(at(10, 51), 741.70)]
    _, orders = drive(RcFadeBook("10k"), xsp_path(path) + chain(DAY, OPEN, CLOSE), OPEN,
                      at(11, 0))
    assert opens(orders) == []


def test_same_pattern_at_0940_trades():
    """Owner 2026-12-08: no 09:45 start; a turn in the first 15 minutes is traded."""
    path = [(OPEN, 740.00), (at(9, 35), 742.10), (at(9, 40), 741.70)]
    ctx, orders = drive(RcFadeBook("10k"), xsp_path(path) + chain(DAY, OPEN, CLOSE), OPEN,
                        at(9, 44, 59))
    [(ts, o)] = opens(orders)
    assert ts == at(9, 40) and [l.symbol[-9:] for l in o.legs] == ["C00742000", "C00744000"]


def test_overnight_price_gives_no_trade():
    t0 = at(3, 0)
    quotes = xsp_path([(t0, 740.0), (t0 + timedelta(minutes=10), 742.10),
                       (t0 + timedelta(minutes=15), 741.70)])
    quotes += chain(DAY, t0, CLOSE)
    ctx, orders = drive(RcFadeBook("10k"), quotes, t0, t0 + timedelta(minutes=20))
    assert orders == [] and ctx.decisions == []


def test_no_atr_gives_no_trade():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    book = RcFadeBook("10k")
    ctx = BookCtx(SimAccount(book.account_name, book.limits), shared(quotes, daily={}))
    ctx.account.start_day(10000.0)
    _, orders = drive(book, quotes, OPEN, at(10, 26), ctx=ctx)
    assert orders == []
    # M3: logged once a day, at the first evaluation from 09:30 (owner 2026-12-08)
    assert [(d.ts, d.key, d.reasons) for d in ctx.decisions] == [
        (at(9, 30), "rc_fade:20261204:0", ("no_atr",))]


def test_pre_open_row_never_becomes_the_open():
    # C1: a pre-open $XSP row (exchange time the previous evening, the previous close 735) is
    # still live at 09:30:00-09:30:02; the session's prints start at 09:30:03
    pre = Quote(SPOT, datetime(2026, 12, 3, 16, 15, tzinfo=ET), 735.0, 735.0, last=735.0,
                seen_first=at(9, 29, 57), seen_last=at(9, 30, 2))
    path = [(at(9, 30, 3), 740.00), (at(10, 20), 740.90), (at(10, 25), 740.50)]
    quotes = [pre] + xsp_path(path) + chain(DAY, OPEN, CLOSE)
    book = RcFadeBook("10k")
    ctx, orders = drive(book, quotes, OPEN, at(10, 30))
    tr = ctx.own["trackers"]["XSP"]
    assert (tr.open, tr.open_at) == (740.00, at(9, 30, 3))
    assert tr.low == 740.00
    assert orders == [] and ctx.decisions == []


def test_after_1300_the_expiry_is_the_next_session():
    path = [(OPEN, 740.00), (at(12, 30), 740.00), (at(13, 0), 742.10), (at(13, 5), 741.70)]
    quotes = xsp_path(path) + chain(NEXT, OPEN, CLOSE)
    _, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(13, 6))
    [(t, o)] = opens(orders)
    assert t == at(13, 5)
    assert o.legs[0].symbol == occ_schwab("XSP", NEXT, "C", 742)


def test_expiry_and_time_exit_rules():
    b = RcFadeBook("10k")
    assert b.expiry(at(12, 59)) == DAY
    assert b.expiry(at(13, 0)) == NEXT
    xmas = date(2026, 12, 24)        # early close 13:00: 0DTE cutoff 10:00
    assert b.expiry(at(9, 55, day=xmas)) == xmas
    assert b.expiry(at(10, 5, day=xmas)) == date(2026, 12, 28)
    # time exit: min(15:45 on the expiry day (close - 15 min on an early close), entry + hold)
    assert b.time_exit(xmas, at(9, 55, day=xmas)) == at(10, 55, day=xmas)
    hold = RcFadeBook("10k", name="rc_fade_hold", max_hold_min=None)
    assert hold.time_exit(xmas, at(9, 55, day=xmas)) == at(12, 45, day=xmas)
    assert hold.time_exit(DAY, at(10, 25)) == at(15, 45)
    assert b.time_exit(DAY, at(15, 0)) == at(15, 45)


def test_early_close_day_trades_0dte_and_time_exits_by_1245():
    xmas = date(2026, 12, 24)
    o_ = at(9, 30, day=xmas)
    path = [(o_, 740.00), (at(9, 46, day=xmas), 742.10), (at(9, 51, day=xmas), 741.70)]
    quotes = xsp_path(path, xmas) + chain(xmas, o_, at(13, 15, day=xmas))
    book = RcFadeBook("10k", name="rc_fade_hold", max_hold_min=None)
    ctx, orders = drive(book, quotes, o_, at(12, 50, day=xmas), day=xmas)
    [(t, o)] = opens(orders)
    assert t == at(9, 51, day=xmas)
    assert o.legs[0].symbol == occ_schwab("XSP", xmas, "C", 742)
    [(tc, c)] = closes(orders)
    assert tc <= at(12, 45, day=xmas)
    assert ctx.meta[c.id].reason == "time_exit"


# --- entry checks ----------------------------------------------------------------------------
def test_stale_short_leg_logs_no_live_chain():
    quotes = xsp_path(UP_TURN) + [
        q for q in chain(DAY, OPEN, CLOSE) if q.symbol != occ_schwab("XSP", DAY, "C", 742)]
    quotes.append(leg(DAY, "C", 742, 1.00, 1.10, OPEN, at(10, 0)))     # last seen 10:00
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 26))
    assert opens(orders) == []
    # waited for a live chain until second 59 of the trigger's minute
    assert codes(ctx) == [(at(10, 25, 59), ("no_live_chain",))]


def test_entry_waits_within_the_minute_for_the_chain_poll():
    # the recorder observes the chain about once a minute: the 742C is seen only at 10:25:20
    quotes = xsp_path(UP_TURN) + [
        q for q in chain(DAY, OPEN, CLOSE) if q.symbol != occ_schwab("XSP", DAY, "C", 742)]
    quotes += [leg(DAY, "C", 742, 1.00, 1.10, at(10, m, 20), at(10, m, 20)) for m in (25, 26)]
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 27))
    [(t, o)] = opens(orders)
    assert t == at(10, 25, 20) and o.limit == pytest.approx(0.50)
    assert o.legs[0].symbol == occ_schwab("XSP", DAY, "C", 742)
    # it fills at the next observation of every leg at least 2 s after submission
    assert ctx.trades["rc_fade:20261204:0"].opened_at == at(10, 26, 20)


def test_small_credit_logs_credit_too_small():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE, slope=0.04)
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 26))
    # 2-wide mid 0.08 < 0.10
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 25), ("credit_too_small",))]


def test_limit_rounds_the_mid_down_to_the_cent():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE) + [
        leg(DAY, "C", 742, 1.00, 1.11, OPEN, CLOSE)]
    _, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 26))
    [(_, o)] = opens(orders)
    assert o.limit == pytest.approx(0.50)      # mid 0.505


def test_governor_rejection_is_logged_with_its_reason():
    cpi = Event(DAY, time(10, 30), "CPI")       # window 10:20 - 10:45
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 26), calendar=[cpi])
    assert opens(orders) == []
    [d] = ctx.decisions
    assert (d.ts, d.key, d.accepted, d.reasons) == (
        at(10, 25), "rc_fade:20261204:0", False, ("event_window",))


def test_on_alert_ignores_channel_events():
    book = RcFadeBook("10k")
    ctx = BookCtx(SimAccount(book.account_name, book.limits), shared([]))
    assert book.on_alert(object(), [object()], at(10, 0), ctx) == []
    assert ctx.decisions == []


# --- exits -----------------------------------------------------------------------------------
def _entered(extra, t1, **kw):
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE) + extra
    return drive(RcFadeBook("10k", **kw), quotes, OPEN, t1)


def _move(t, short_bid, short_ask):
    """From t, the 742C/744C close combo is (short_bid - 0.60, short_ask - 0.50)."""
    return [leg(DAY, "C", 742, short_bid, short_ask, t, CLOSE)]


def test_entry_fills_and_take_profit_at_60_pct_of_credit():
    ctx, orders = _entered(_move(at(10, 40), 0.80, 0.91), at(10, 45))   # close mid 0.305
    key = "rc_fade:20261204:0"
    assert ctx.trades[key].entry == pytest.approx(0.50)
    assert closes(orders) == []      # 0.305 > 0.30
    ctx, orders = _entered(_move(at(10, 40), 0.80, 0.90), at(10, 45))   # close mid 0.30
    [(t, c)] = closes(orders)
    assert t == at(10, 40) and ctx.meta[c.id].reason == "take_profit"
    assert c.limit == pytest.approx(0.30)
    t = ctx.trades[key]
    assert t.reason == "take_profit" and t.exit == pytest.approx(0.30)


def test_tp30_keeps_30_pct():
    ctx, orders = _entered(_move(at(10, 40), 0.85, 0.95), at(10, 45), tp_keep=0.30,
                           name="rc_fade_tp30")
    # close mid 0.35 = 0.70 x 0.50
    [(_, c)] = closes(orders)
    assert ctx.meta[c.id].reason == "take_profit"
    ctx, orders = _entered(_move(at(10, 40), 0.85, 0.95), at(10, 45))   # 0.35 > 0.30: hold
    assert closes(orders) == []


def test_stop_at_twice_the_credit():
    ctx, orders = _entered(_move(at(10, 40), 1.49, 1.60), at(10, 41))   # mid 0.995
    assert closes(orders) == []
    ctx, orders = _entered(_move(at(10, 40), 1.50, 1.60), at(10, 41))   # mid 1.00
    [(t, c)] = closes(orders)
    assert t == at(10, 40) and ctx.meta[c.id].reason == "stop"
    # M4: at the natural debit at once (1.60 - 0.50), as t1_disciplined's urgent exits
    assert c.limit == pytest.approx(1.10)
    t = ctx.trades["rc_fade:20261204:0"]
    assert (t.closed_at, t.reason, t.exit) == (at(10, 40, 2), "stop", pytest.approx(1.10))


def test_stop_replaces_a_working_take_profit():
    # take profit at the mid 0.30 never fills (the quotes widen at 10:40:01, mid 0.45); at
    # 10:40:30 the short leg jumps (close combo (0.90, 1.20), mid 1.05 >= 1.00): the TP is
    # cancelled and a stop placed at the natural 1.20, which fills 2 s later
    extra = (_move(at(10, 40), 0.80, 0.90) + _move(at(10, 40, 1), 0.80, 1.20)
             + _move(at(10, 40, 30), 1.50, 1.70))
    ctx, orders = _entered(extra, at(10, 41))
    cs = closes(orders)
    assert [(t, c.limit) for t, c in cs] == [(at(10, 40), pytest.approx(0.30)),
                                             (at(10, 40, 30), pytest.approx(1.20))]
    assert [ctx.meta[c.id].reason for _, c in cs] == ["take_profit", "stop"]
    tr = ctx.trades["rc_fade:20261204:0"]
    assert (tr.reason, tr.closed_at, tr.exit) == ("stop", at(10, 40, 32), pytest.approx(1.20))


def test_time_exit_60_min_after_entry():
    ctx, orders = _entered([], at(11, 30))
    opened = ctx.trades["rc_fade:20261204:0"].opened_at
    assert opened == at(10, 25, 2)
    [(t, c)] = closes(orders)
    assert t == opened + timedelta(minutes=60)
    assert ctx.meta[c.id].reason == "time_exit"
    assert c.limit == pytest.approx(0.60)       # natural: 1.10 - 0.50


def _late_turn(peak, day=DAY):
    """Flat 740 from the open, up to 742.10 at `peak`, back to 741.70 five minutes later."""
    return [(OPEN, 740.00), (peak - timedelta(minutes=30), 740.00), (peak, 742.10),
            (peak + timedelta(minutes=5), 741.70)]


def test_60_min_variant_enters_until_1445_only():
    quotes = xsp_path(_late_turn(at(15, 0))) + chain(NEXT, OPEN, CLOSE)   # trigger 15:05
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(15, 10))
    assert orders == [] and ctx.decisions == []
    quotes = xsp_path(_late_turn(at(14, 40))) + chain(NEXT, OPEN, CLOSE)  # trigger 14:45
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(15, 50))
    [(t, _)] = opens(orders)
    assert t == at(14, 45)
    # next-session expiry: the exit is entry + 60 min (fill 14:45:02), still before 16:00
    [(tc, c)] = closes(orders)
    assert tc == at(15, 45, 2) and ctx.meta[c.id].reason == "time_exit"
    assert ctx.trades[c.ref].closed_at == at(15, 45, 4)
    xmas = date(2026, 12, 24)
    assert RcFadeBook("10k").entry_open(at(11, 45, day=xmas))
    assert not RcFadeBook("10k").entry_open(at(11, 46, day=xmas))


def test_hold_variant_enters_0dte_only_before_the_cutoff():
    hold = RcFadeBook("10k", name="rc_fade_hold", max_hold_min=None)
    quotes = xsp_path(_late_turn(at(13, 0))) + chain(NEXT, OPEN, CLOSE)   # trigger 13:05
    ctx, orders = drive(hold, quotes, OPEN, at(13, 10))
    assert orders == [] and ctx.decisions == []
    assert hold.entry_open(at(12, 59, 59)) and not hold.entry_open(at(13, 0))


def test_close_steps_toward_natural_every_60_s():
    # take profit priced at the mid 0.30; from 10:40:01 the quotes widen to a close combo of
    # (0.20, 0.70), mid 0.45: the order steps 0.05 a minute and fills at 0.45
    extra = _move(at(10, 40), 0.80, 0.90) + _move(at(10, 40, 1), 0.80, 1.20)
    ctx, orders = _entered(extra, at(10, 44))
    cs = closes(orders)
    assert [t for t, _ in cs] == [at(10, 40), at(10, 41), at(10, 42), at(10, 43)]
    assert [c.limit for _, c in cs] == pytest.approx([0.30, 0.35, 0.40, 0.45])
    t = ctx.trades["rc_fade:20261204:0"]
    assert t.closed_at == at(10, 43, 2) and t.exit == pytest.approx(0.45)


def test_hold_variant_has_no_60_min_exit():
    ctx, orders = _entered([], at(11, 30), max_hold_min=None, name="rc_fade_hold")
    assert closes(orders) == []


# --- frequency -------------------------------------------------------------------------------
def _turns(starts):
    """A new high at each start + 5 min (742.10, 743.10, ...), retraced 0.50 by start + 10
    (0.40 at start + 9)."""
    pts = [(OPEN, 740.00)]
    for k, s in enumerate(starts):
        hi = 742.10 + k
        pts += [(s, pts[-1][1]), (s + timedelta(minutes=5), hi),
                (s + timedelta(minutes=10), round(hi - 0.50, 2))]
    return pts


def test_no_second_entry_while_one_is_open():
    starts = [at(10, 0), at(10, 30)]
    quotes = xsp_path(_turns(starts)) + chain(DAY, OPEN, CLOSE)
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(10, 45))
    [(t, _)] = opens(orders)
    assert t == at(10, 9)
    assert (at(10, 39), ("position_open",)) in codes(ctx)


def test_at_most_three_entries_a_day():
    starts = [at(10, 0), at(11, 20), at(12, 40), at(14, 0)]
    quotes = xsp_path(_turns(starts)) + chain(DAY, OPEN, CLOSE) + chain(NEXT, OPEN, CLOSE)
    # each short leg cheapens 12 min after its turn: a take profit (two time-exit losses would
    # close the side through the governor)
    for k, s in enumerate(starts[:3]):
        m = 0.85 - 0.25 * k
        quotes.append(leg(DAY, "C", 742 + k, m - 0.05, m + 0.05, s + timedelta(minutes=12),
                          CLOSE))
    ctx, orders = drive(RcFadeBook("10k"), quotes, OPEN, at(14, 15))
    assert [t for t, _ in opens(orders)] == [at(10, 9), at(11, 29), at(12, 49)]
    assert [o.ref for _, o in opens(orders)] == [
        "rc_fade:20261204:0", "rc_fade:20261204:1", "rc_fade:20261204:2"]
    assert len(closes(orders)) == 3
    assert (at(14, 9), ("max_entries",)) in codes(ctx)
    assert sum(1 for _, r in codes(ctx) if r == ("max_entries",)) == 1   # logged once per turn


# --- replay and report -----------------------------------------------------------------------
def test_replay_runs_own_books_from_the_open_with_no_channel_events():
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    inp = ReplayInput(DAY, [], ListQuoteSource(quotes), {"XSP": 741.0}, {},
                      daily={SPOT: BARS})
    res = run_replay(inp, [RcFadeBook("10k"), RcFadeBook("1k")])
    [t] = res["rc_fade/10k"].trades
    assert t.key == "rc_fade:20261204:0" and t.reason == "time_exit"
    assert t.opened_at == at(10, 25, 2)
    assert res["rc_fade/1k"].trades[0].key == "rc_fade:20261204:0"
    assert run_replay(inp, [RcFadeBook("10k")]) == run_replay(inp, [RcFadeBook("10k")])


def test_make_own_books_names_the_variants():
    from desk.books.report import make_own_books
    assert [b.account_name for b in make_own_books()][:6] == [
        "rc_fade/10k", "rc_fade/1k", "rc_fade_tp30/10k", "rc_fade_tp30/1k",
        "rc_fade_hold/10k", "rc_fade_hold/1k"]
    tp30 = make_own_books()[2]
    assert (tp30.tp_keep, tp30.stop_mult, tp30.max_hold_min) == (0.30, 2.0, 60)
    hold = make_own_books()[4]
    assert (hold.tp_keep, hold.stop_mult, hold.max_hold_min) == (0.40, 2.0, None)


def test_load_replay_input_reads_xsp_daily_bars(tmp_path):
    from desk.books.replay import load_replay_input
    from desk.books.store import BooksStore
    from desk.channels import ChannelStore
    cdb = str(tmp_path / "channels.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    bars = [DailyBar(d, 1, 2, 0, 1) for d in sessions_from(date(2026, 8, 1), 70)]
    store.add_daily_bars("$XSP", bars + [DailyBar(DAY, 1, 2, 0, 1)])
    inp = load_replay_input(store, cdb, DAY)
    assert inp.daily["$XSP"] == bars[-60:]
    store.conn.execute("drop table daily_bars")
    assert load_replay_input(store, cdb, DAY).daily == {}


def test_report_has_an_own_books_section(tmp_path, monkeypatch):
    from desk.books.report import main
    from desk.books.store import BooksStore
    from desk.channels import ChannelStore
    monkeypatch.setenv("FOLLOW_CHANNEL", "T1test")
    monkeypatch.setenv("RC_CHANNEL", "RCtest")
    cdb, bdb = str(tmp_path / "channels.db"), str(tmp_path / "books.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(bdb)
    store.add_quotes(xsp_path(UP_TURN) + chain(DAY, OPEN, at(11, 30)), "schwab")
    store.add_daily_bars(SPOT, BARS)
    store.conn.close()
    out = tmp_path / "b.md"
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(out), "--channels", "own"]) == 0
    text = out.read_text()
    assert "## Own books" in text and "## Channel" not in text
    assert (tmp_path / "b-rc_fade_hold-1k-trades.csv").exists()
    realised = text[text.index("### Trades (realised)"):text.index("### Open at replay end")]
    marked = text[text.index("### Open at replay end (marked, unrealised)"):
                  text.index("### Decisions")]
    # rc_fade time-exits (realised); rc_fade_hold has no XSP settlement value: unsettled,
    # reported at its mark in the open section only. The 1k accounts trade XSP; the 10k ones
    # trade SPX, which this day has no data for.
    assert "| rc_fade/1k | rc_fade:20261204:0 |" in realised and "time_exit" in realised
    assert "rc_fade_hold" not in realised and "rc_fade/10k" not in realised
    assert "| rc_fade_hold/1k | rc_fade_hold:20261204:0 |" in marked and "unsettled" in marked


# --- SPX (the pre-registered 10k accounts, owner 2026-12-08) ---------------------------------
SPX_BARS = [DailyBar(d, 1000, 1040, 960, 1000) for d in sessions_from(date(2026, 11, 2), 15)]        # ATR(14) 80: 0.25 x ATR = 20, 0.05 x ATR = 4


def spx_path(points):
    return [Quote("$SPX", q.ts, q.bid * 10, q.ask * 10, last=q.last * 10, seen_first=q.seen_first,
                  seen_last=q.seen_last)
            for q in xsp_path([(t, p / 10) for t, p in points])]


def spx_chain(expiry, t0, t1, shift=0):
    """SPXW strikes 7300..7550 (+ shift) every 5, both rights, legs priced so that a 10-wide
    spread off 7420C or 7380P (+ shift) is (4.80, 5.20), mid 5.00."""
    from desk.books.schwab import option_root
    root, _ = option_root("SPX", expiry)
    out = []
    for k in range(7300 + shift, 7555 + shift, 5):
        for right, d in (("C", k - 7420 - shift), ("P", 7380 + shift - k)):
            m = max(10.0 - 0.5 * d, 0.5)
            out.append(Quote(occ_schwab(root, expiry, right, k), t0, round(m - 0.1, 6),
                             round(m + 0.1, 6), seen_first=t0, seen_last=t1))
    return out


def spx_book(**kw):
    from desk.books.own import SPX_FADE_LIMITS
    return RcFadeBook("10k", product="SPX", limits=SPX_FADE_LIMITS, **kw)


def spx_drive(book, path, t1):
    quotes = spx_path(path) + spx_chain(DAY, OPEN, CLOSE)
    ctx = BookCtx(SimAccount(book.account_name, book.limits),
                  Shared(DAY, ListQuoteSource(quotes), (), settlement_time(DAY), frozenset(), {},
                         daily={"$SPX": SPX_BARS}))
    ctx.account.start_day(float(book.limits.balance))
    return drive(book, quotes, OPEN, t1, ctx=ctx)


def test_spx_up_turn_sells_a_10_wide_bear_call_on_the_5_point_grid_uncapped():
    path = [(OPEN, 7400.0), (at(9, 45), 7400.0), (at(10, 20), 7421.0), (at(10, 25), 7417.0)]
    ctx, orders = spx_drive(spx_book(), path, at(10, 26))
    [(t, o)] = opens(orders)
    assert t == at(10, 25)
    assert strikes(o) == [("C", 7420.0, "sell"), ("C", 7430.0, "buy")]
    assert o.legs[0].symbol.startswith("SPXW")
    assert o.limit == pytest.approx(5.00)
    [d] = [d for d in ctx.decisions if d.accepted]          # ~$500 max loss: no cap refuses it
    assert ctx.own["entries"][d.key]["max_loss"] > 200


def test_spx_down_turn_sells_a_10_wide_bull_put():
    path = [(OPEN, 7400.0), (at(9, 45), 7400.0), (at(10, 20), 7379.0), (at(10, 25), 7383.0)]
    _, orders = spx_drive(spx_book(), path, at(10, 26))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("P", 7380.0, "sell"), ("P", 7370.0, "buy")]


def test_spx_move_threshold_scales_with_the_spx_atr():
    path = [(OPEN, 7400.0), (at(9, 45), 7400.0), (at(10, 20), 7419.0), (at(10, 25), 7414.0)]
    _, orders = spx_drive(spx_book(), path, at(10, 26))     # 19 < 0.25 x 80
    assert opens(orders) == []


def test_unknown_product_is_refused():
    with pytest.raises(ValueError):
        RcFadeBook("10k", product="NDX")


def test_make_own_books_10k_fade_on_spx_1k_on_xsp():
    from desk.books.report import make_own_books
    fade = [b for b in make_own_books() if b.account_name.startswith("rc_fade")]
    for b in fade:
        if b.variant == "10k":
            assert b.products == ("SPX",) and b.width() == 10
            assert (b.limits.per_trade, b.limits.daily_cap, b.limits.open_risk) == (None,) * 3
        else:
            assert b.products == ("XSP",) and b.width() == 1 and b.limits.per_trade == 100


# --- rc_fade_atr5 and session-only daily bars (owner 2026-12-08) -------------------------------
def test_atr5_triggers_on_a_move_the_14_day_atr_calls_too_small():
    # 10 wide days (range 20) then 5 quiet ones (range 4): ATR14 ~ 15.7 (0.25x = 3.9),
    # ATR5 = 4 (0.25x = 1.0, turn 0.2). XSP up 2.10 from the open, back 0.40.
    wide = [DailyBar(date(2026, 11, 2) + timedelta(days=i), 100, 110, 90, 100) for i in range(10)]
    calm = [DailyBar(date(2026, 11, 12) + timedelta(days=i), 100, 102, 98, 100) for i in range(5)]
    daily = {SPOT: wide + calm}
    quotes = xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE)
    for book, n in ((RcFadeBook("10k"), 0), (RcFadeBook("10k", name="rc_fade_atr5", atr_days=5), 1)):
        ctx = BookCtx(SimAccount(book.account_name, book.limits),
                      shared(quotes, daily=daily))
        ctx.account.start_day(float(book.limits.balance))
        _, orders = drive(book, quotes, OPEN, at(10, 26), ctx=ctx)
        assert len(opens(orders)) == n, book.account_name
    assert "x ATR5 4.00" in ctx.own["entries"]["rc_fade_atr5:20261204:0"]["why"]


def test_make_own_books_adds_rc_fade_atr5_on_spx_and_xsp():
    from desk.books.report import make_own_books
    books = [b for b in make_own_books() if b.account_name.startswith("rc_fade_atr5")]
    assert [b.account_name for b in books] == ["rc_fade_atr5/10k", "rc_fade_atr5/1k"]
    assert [(b.products, b.atr_days, b.tp_keep, b.stop_mult, b.max_hold_min) for b in books] == [
        (("SPX",), 5, 0.40, 2.0, 60), (("XSP",), 5, 0.40, 2.0, 60)]


def test_daily_bars_skip_weekend_rows(tmp_path):
    from desk.books.store import BooksStore
    store = BooksStore(str(tmp_path / "b.db"))
    fri, sat, mon = date(2026, 12, 4), date(2026, 12, 5), date(2026, 12, 7)
    bars = [DailyBar(d, 1, 2, 0, 1) for d in (fri, sat, mon)]
    assert store.add_daily_bars("$SPX", bars) == 2          # the Saturday row is not stored
    store.conn.execute("insert into daily_bars values ('$SPX', '2026-12-06', 1, 1, 1, 1)")
    assert [b.day for b in store.daily_bars("$SPX", date(2026, 12, 8), 2)] == [fri, mon]
