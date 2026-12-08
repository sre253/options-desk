"""premium on synthetic days. Monday 2026-12-07: the recorded expiries are Dec 7..11, so the
farthest within 1-7 DTE is Fri Dec 11 (4 DTE). XSP spot 686.2 at 10:00 after a 682.0 low and an
689.5 high; the ATM (686) straddle is solved to 12.8, so EM = 12.8 (the 6.7 fixtures)."""
import math
from datetime import date, datetime, time, timedelta

import pytest

from desk.books.account import SimAccount
from desk.books.calendar import Event
from desk.books.followers import BookCtx, Shared, _Meta
from desk.books.market import realised_vol, trend_of
from desk.books.model import DailyBar, Quote
from desk.books.own import (PremiumBook, call_bound, first_call_strike, first_put_strike,
                            put_bound)
from desk.books.replay import ListQuoteSource, ReplayInput, _fill_step, run_replay, \
    settlement_time
from desk.books.schwab import occ_schwab
from desk.books.sim import ET, Leg, Order
from desk.books.vol import RISK_FREE, bs_price, delta, implied_vol, trading_year_fraction

DAY = date(2026, 12, 7)
EXP = date(2026, 12, 11)
H = 686.2               # the last daily close and today's spot at 10:00


def at(h, m, s=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


OPEN = at(9, 30)
END = at(16, 15)


def _solve(f, target, lo=0.01, hi=3.0):
    """x in [lo, hi] with f(x) = target, f increasing."""
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < target else (lo, mid)
    return (lo + hi) / 2


def T(u="XSP", now=None):
    return trading_year_fraction(now or at(10, 0), EXP, u)


def atm_sigma(spot=H, em=12.8, u="XSP"):
    k = round(spot)
    return _solve(lambda s: bs_price("C", spot, k, T(u), RISK_FREE, s)
                  + bs_price("P", spot, k, T(u), RISK_FREE, s), em)


SIG = atm_sigma()


def closes_for(rv, kind="bull", h=H):
    """61 closes, the last h, whose last 10 log returns alternate -/+a (+/-a in a bear),
    realised vol rv; the 50 before rise (bull), fall (bear) or sit at h (no trend)."""
    a = rv / math.sqrt(252) / math.sqrt(10 / 9)
    slope = {"bull": 0.2, "bear": -0.2, None: 0.0}[kind]
    out = [h - slope * (50 - i) for i in range(50)]
    for j in range(11):
        out.append(h * math.exp(a if kind == "bear" else -a) if j % 2 else h)
    return out


def bars_for(closes):
    d0 = DAY - timedelta(days=len(closes) + 5)
    return [DailyBar(d0 + timedelta(days=i), c, c, c, c) for i, c in enumerate(closes)]


def daily(ratio=1.35, kind="bull", sym="$XSP", sigma=SIG):
    return {sym: bars_for(closes_for(sigma / ratio, kind))}


def spot_path(points, sym="$XSP", etf=False, end=None):
    """Prints every second, linear between (time, price) points, flat after the last until
    16:15 (one spanning quote). ETF quotes carry bid/ask around the price (mid = price)."""
    out = []

    def q(t, p, **kw):
        if etf:
            return Quote(sym, t, round(p - 0.01, 6), round(p + 0.01, 6), last=p, **kw)
        return Quote(sym, t, p, p, last=p, **kw)
    for (t0, p0), (t1, p1) in zip(points[:-1], points[1:]):
        n = int((t1 - t0).total_seconds())
        for k in range(n):
            out.append(q(t0 + timedelta(seconds=k), round(p0 + (p1 - p0) * k / n, 6)))
    t, p = points[-1]
    out.append(q(t, p, seen_first=t, seen_last=end or END))
    return out


PATH = [(OPEN, 686.0), (at(9, 40), 682.0), (at(9, 50), 689.5), (at(10, 0), H)]


def chain(t0, t1, spot=H, sigma=SIG, u="XSP", skew=0.8, override=None, expiry=EXP,
          half=0.01, stale=()):
    """Strikes spot +- 20, both rights, priced by Black-Scholes at `sigma` within 3 points of
    spot and sigma x skew beyond (so the shorts at the bounds are well inside 0.20 delta);
    override[(right, k)] sets a strike's vol. Quoted price -/+ half, seen t0..t1 (stale
    symbols: seen until t0 + 1 s only)."""
    override = override or {}
    tau = trading_year_fraction(t0, expiry, u)
    out = []
    for k in range(round(spot) - 20, round(spot) + 21):
        for right in ("C", "P"):
            s = override.get((right, k), sigma if abs(k - spot) <= 3 else sigma * skew)
            p = bs_price(right, spot, k, tau, RISK_FREE, s)
            sym = occ_schwab(u, expiry, right, k)
            last = t0 + timedelta(seconds=1) if (right, k) in stale else t1
            out.append(Quote(sym, t0, max(round(p - half, 6), 0.0), round(p + half, 6),
                             seen_first=t0, seen_last=last))
    return out


def shared(quotes, day=DAY, calendar=(), dly=None):
    return Shared(day, ListQuoteSource(quotes), tuple(calendar), settlement_time(day),
                  frozenset(), {}, daily=daily() if dly is None else dly)


def drive(book, quotes, t0, t1, day=DAY, calendar=(), dly=None, ctx=None):
    if ctx is None:
        ctx = BookCtx(SimAccount(book.account_name, book.limits),
                      shared(quotes, day, calendar, dly))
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


def codes(ctx, no_spot=False):
    """Rejections; no_spot rows (SPY has no data in most tests) only when asked."""
    return [(d.ts, d.reasons) for d in ctx.decisions
            if not d.accepted and (no_spot or d.reasons != ("no_spot",))]


def base(t0=at(10, 0), t1=at(10, 20), **kw):
    return spot_path(PATH) + chain(t0, t1, **kw)


# --- the synthetic market is what it claims -------------------------------------------------
def test_fixture_market():
    k = 686
    em = bs_price("C", H, k, T(), RISK_FREE, SIG) + bs_price("P", H, k, T(), RISK_FREE, SIG)
    assert em == pytest.approx(12.8, abs=1e-6)
    assert realised_vol(closes_for(0.15), 10) == pytest.approx(0.15)
    assert trend_of(closes_for(0.15, "bull")) == "bull"
    assert trend_of(closes_for(0.15, "bear")) == "bear"
    assert trend_of(closes_for(0.15, None)) is None


# --- the 6.7 worked fixtures ----------------------------------------------------------------
def test_worked_fixture_put_reviewers_case():
    b = put_bound(680, 7, 675)
    assert b == pytest.approx(673)
    assert first_put_strike(b, 1) == 673


def test_worked_fixture_call_mirror():
    b = call_bound(680, 7, 684)
    assert b == pytest.approx(687)
    assert first_call_strike(b, 1) == 687


def test_worked_fixture_put_686():
    b = put_bound(686.2, 12.8, 682.0)
    assert b == pytest.approx(673.4)
    assert first_put_strike(b, 1) == 673


def test_worked_fixture_call_686():
    b = call_bound(686.2, 12.8, 689.5)
    assert b == pytest.approx(699.0)
    assert first_call_strike(b, 1) == 699


def test_day_extremes_bind_when_beyond_the_expected_move():
    assert put_bound(680, 3, 675) == 675 and call_bound(680, 3, 686) == 686


# --- entries --------------------------------------------------------------------------------
def test_bull_trend_sells_a_put_spread_at_the_bound_strike():
    ctx, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 1))
    [(t, o)] = opens(orders)
    assert t == at(10, 0)
    assert strikes(o) == [("P", 673.0, "sell"), ("P", 671.0, "buy")]
    assert o.legs[0].symbol == occ_schwab("XSP", EXP, "P", 673)
    assert o.ref == "premium:20261207:0" and o.is_credit
    assert o.deadline == at(10, 10)
    assert o.limit >= 0.10
    [d] = [d for d in ctx.decisions if d.accepted]
    assert (d.ts, d.key) == (at(10, 0), "premium:20261207:0")
    why = ctx.own["why"]["premium:20261207:0"]
    assert why["em"] == pytest.approx(12.8, abs=1e-6)
    assert why["bound"] == pytest.approx(673.4) and why["trend"] == "bull"
    assert why["iv_ratio"] == pytest.approx(1.35, abs=1e-3)


def test_bear_trend_sells_a_call_spread_at_the_bound_strike():
    ctx, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 1),
                        dly=daily(kind="bear"))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("C", 699.0, "sell"), ("C", 701.0, "buy")]


def test_1k_uses_width_1():
    _, orders = drive(PremiumBook("1k"), base(), OPEN, at(10, 1))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("P", 673.0, "sell"), ("P", 672.0, "buy")]


def test_no_trend_gives_one_four_leg_iron_condor():
    ctx, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 5), dly=daily(kind=None))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("P", 673.0, "sell"), ("P", 671.0, "buy"),
                          ("C", 699.0, "sell"), ("C", 701.0, "buy")]
    quotes = {q.symbol: q for q in base()}
    mid = sum((1 if l.side == "sell" else -1) * (quotes[l.symbol].bid + quotes[l.symbol].ask) / 2
              for l in o.legs)
    assert o.limit == pytest.approx(math.floor(round(mid * 100, 6)) / 100)
    # filled: one position, width 2 (one side can lose), 4-leg fees
    pos = ctx.account.positions["premium:20261207:0"]
    assert pos.width == 2 and len(pos.legs) == 4 and pos.style == "iron_condor"
    assert pos.max_loss == pytest.approx((2 - pos.entry_credit) * 100 + 2 * 4 * 0.65)
    assert ctx.trades["premium:20261207:0"].open_commission == pytest.approx(4 * 0.65)


def test_strike_at_022_delta_is_skipped_for_the_next_one_out():
    s = _solve(lambda v: abs(delta("P", H, 673, T(), RISK_FREE, v)), 0.22)
    assert abs(delta("P", H, 673, T(), RISK_FREE, s)) == pytest.approx(0.22, abs=1e-6)
    _, orders = drive(PremiumBook("10k"), base(override={("P", 673): s}), OPEN, at(10, 1))
    [(_, o)] = opens(orders)
    assert strikes(o) == [("P", 672.0, "sell"), ("P", 670.0, "buy")]


def test_delta_uses_each_strikes_own_iv():
    # 673 at 0.20 |delta| exactly passes
    s = _solve(lambda v: abs(delta("P", H, 673, T(), RISK_FREE, v)), 0.1999)
    _, orders = drive(PremiumBook("10k"), base(override={("P", 673): s}), OPEN, at(10, 1))
    [(_, o)] = opens(orders)
    assert strikes(o)[0] == ("P", 673.0, "sell")


def test_iv_ratio_119_trades_only_under_premium_iv11():
    dly = daily(ratio=1.19)
    ctx, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 1), dly=dly)
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0), ("iv_not_rich",))]
    ctx, orders = drive(PremiumBook("10k", name="premium_iv11", iv_ratio=1.1), base(), OPEN,
                        at(10, 1), dly=dly)
    [(_, o)] = opens(orders)
    assert o.ref == "premium_iv11:20261207:0"


def test_cpi_inside_every_candidates_life_gives_no_trade():
    cpi = Event(date(2026, 12, 8), time(8, 30), "CPI")     # tomorrow: blocks Dec 8..11
    ctx, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 1), calendar=[cpi])
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0), ("event_in_life",))]
    later = Event(date(2026, 12, 14), time(8, 30), "CPI")     # after Friday's settlement
    _, orders = drive(PremiumBook("10k"), base(), OPEN, at(10, 1), calendar=[later])
    assert len(opens(orders)) == 1


def test_stale_atm_quote_gives_no_live_chain():
    quotes = base(t0=at(9, 59), stale=(("C", 686),))
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1))
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0, 59), ("no_live_chain",))]


def test_entry_waits_within_the_minute_for_the_chain_poll():
    quotes = spot_path(PATH) + chain(at(10, 0, 20), at(10, 20))
    _, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1))
    [(t, o)] = opens(orders)
    assert t == at(10, 0, 20)
    assert strikes(o)[0] == ("P", 673.0, "sell")


def test_evaluated_only_on_the_half_hour_from_1000():
    # the chain is live from 09:30; nothing before 10:00, nothing off the half hour
    quotes = spot_path(PATH) + chain(OPEN, at(10, 20))
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1))
    assert [t for t, _ in opens(orders)] == [at(10, 0)]
    # a 10:15 first chance (chain live only 10:10-10:20) waits for 10:30
    quotes = spot_path(PATH) + chain(at(10, 10), at(10, 40))
    _, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 31))
    assert [t for t, _ in opens(orders)] == [at(10, 30)]


def test_last_evaluation_is_1500():
    quotes = spot_path(PATH) + chain(at(14, 50), END)
    _, orders = drive(PremiumBook("10k"), quotes, at(14, 50), at(15, 31))
    assert [t for t, _ in opens(orders)] == [at(15, 0)]
    quotes = spot_path(PATH) + chain(at(15, 1), END)
    ctx, orders = drive(PremiumBook("10k"), quotes, at(15, 1), at(15, 45))
    assert opens(orders) == [] and ctx.decisions == []


def test_at_most_one_new_position_per_underlying_per_day():
    quotes = spot_path(PATH) + chain(at(10, 0), at(11, 5))
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(11, 1))
    assert [t for t, _ in opens(orders)] == [at(10, 0)]


def test_small_credit_logs_credit_too_small():
    # far-out wings priced near zero: the 673/671 spread is under 0.10
    ctx, orders = drive(PremiumBook("10k"), base(skew=0.35), OPEN, at(10, 1))
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0), ("credit_too_small",))]


def test_no_daily_bars_logs_once():
    ctx, orders = drive(PremiumBook("10k"), base(t1=at(10, 40)), OPEN, at(10, 31), dly={})
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0), ("no_realised_vol",))]


def test_spy_uses_the_quote_mid_and_its_own_chain():
    path = [(OPEN, 686.0), (at(9, 40), 682.0), (at(9, 50), 689.5), (at(10, 0), H)]
    quotes = spot_path(path, "SPY", etf=True) + chain(at(10, 0), at(10, 20), u="SPY",
                                                      sigma=atm_sigma(u="SPY"))
    dly = daily(sym="SPY", sigma=atm_sigma(u="SPY"))
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1), dly=dly)
    [(_, o)] = opens(orders)
    assert o.legs[0].symbol == occ_schwab("SPY", EXP, "P", 673)
    assert strikes(o) == [("P", 673.0, "sell"), ("P", 671.0, "buy")]
    assert ctx.own["trackers"]["SPY"].low == pytest.approx(682.0)


def test_xsp_and_spy_each_trade_once_with_sequential_keys():
    sspy = atm_sigma(u="SPY")
    quotes = (base() + spot_path(PATH, "SPY", etf=True)
              + chain(at(10, 0), at(10, 20), u="SPY", sigma=sspy))
    dly = {**daily(), **daily(sym="SPY", sigma=sspy)}
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1), dly=dly)
    os_ = [o for _, o in opens(orders)]
    assert sorted(o.legs[0].symbol[:3] for o in os_) == ["SPY", "XSP"]
    assert sorted(o.ref for o in os_) == ["premium:20261207:0", "premium:20261207:1"]


def test_products_option_limits_the_underlyings():
    quotes = spot_path(PATH, "SPY", etf=True) + chain(at(10, 0), at(10, 20), u="SPY")
    _, orders = drive(PremiumBook("10k", products=("XSP",)), quotes, OPEN, at(10, 1),
                      dly=daily(sym="SPY"))
    assert opens(orders) == []


def test_expiry_is_the_farthest_recorded_within_1_to_7_dte():
    assert PremiumBook.expiry(DAY) == EXP                                   # Mon -> Fri
    assert PremiumBook.expiry(date(2026, 12, 4)) == date(2026, 12, 10)      # Fri -> Thu
    assert PremiumBook.expiry(date(2026, 12, 10)) == date(2026, 12, 16)     # Thu -> Wed
    assert PremiumBook.expiry(date(2026, 12, 24)) == date(2026, 12, 31)     # holiday gap


def test_on_alert_ignores_channel_events():
    book = PremiumBook("10k")
    ctx = BookCtx(SimAccount(book.account_name, book.limits), shared([]))
    assert book.on_alert(None, [], at(10, 0), ctx) == []


# --- exits ----------------------------------------------------------------------------------
def leg_quotes(o, t0, t1, short_mid, long_mid, half=0.01):
    sell = [l for l in o.legs if l.side == "sell"]
    buy = [l for l in o.legs if l.side == "buy"]
    out = []
    for legs, m in ((sell, short_mid), (buy, long_mid)):
        for l in legs:
            out.append(Quote(l.symbol, t0, round(m - half, 6), round(m + half, 6),
                             seen_first=t0, seen_last=t1))
    return out


def _entered(t_move, until, cost, **kw):
    """Enter at 10:00 (bull put 673/671), then from t_move the spread's close mid is `cost`
    x the credit."""
    book = PremiumBook("10k", **kw)
    ctx, orders = drive(book, base(), OPEN, at(10, 1))
    [(_, o)] = opens(orders)
    credit = ctx.trades[o.ref].entry
    quotes = base() + leg_quotes(o, t_move, END, 0.30 + cost * credit, 0.30)
    ctx2, orders2 = drive(book, quotes, OPEN, until)
    return ctx2, orders2, credit


def test_take_profit_at_50_pct_of_credit():
    ctx, orders, credit = _entered(at(10, 30), at(10, 31), 0.51)
    assert closes(orders) == []
    ctx, orders, credit = _entered(at(10, 30), at(10, 31), 0.50)
    [(t, c)] = closes(orders)
    assert t == at(10, 30) and ctx.meta[c.id].reason == "take_profit"
    assert c.limit == pytest.approx(math.ceil(round(0.5 * credit * 100, 6)) / 100)
    t = ctx.trades["premium:20261207:0"]
    assert t.reason == "take_profit"


def test_stop_at_twice_the_credit_closes_at_natural():
    ctx, orders, credit = _entered(at(10, 30), at(10, 31), 1.99)
    assert closes(orders) == []
    ctx, orders, credit = _entered(at(10, 30), at(10, 31), 2.0)
    [(t, c)] = closes(orders)
    assert t == at(10, 30) and ctx.meta[c.id].reason == "stop"
    assert c.limit == pytest.approx(2 * credit + 0.02)      # natural debit
    assert ctx.trades["premium:20261207:0"].reason == "stop"


def test_time_exit_is_1530_on_the_session_before_expiry():
    b = PremiumBook("10k")
    assert b.time_exit(EXP, at(10, 0)) == at(15, 30, day=date(2026, 12, 10))
    assert b.time_exit(date(2026, 12, 14), at(10, 0)) == at(15, 30, day=date(2026, 12, 11))
    # the session before Dec 28 is the Dec 24 early close: 30 min before its 13:00 close
    assert b.time_exit(date(2026, 12, 28), at(10, 0)) == at(12, 30, day=date(2026, 12, 24))


def test_day_before_expiry_close_at_natural():
    # a position opened earlier expiring tomorrow (Tue Dec 8) is closed at 15:30 today
    book = PremiumBook("10k")
    nxt = date(2026, 12, 8)
    legs = [Leg(occ_schwab("XSP", nxt, "P", 673), "sell"),
            Leg(occ_schwab("XSP", nxt, "P", 671), "buy")]
    q = [Quote(legs[0].symbol, at(15, 0), 0.29, 0.31, seen_first=at(15, 0), seen_last=END),
         Quote(legs[1].symbol, at(15, 0), 0.14, 0.16, seen_first=at(15, 0), seen_last=END)]
    ctx = BookCtx(SimAccount(book.account_name, book.limits), shared(q))
    ctx.account.start_day(10000.0)
    key = "premium:20261207:0"
    o = ctx.new_order(key, legs, 0.20, True, at(15, 0), at(15, 10), "open")
    ctx.place(o, _Meta(key, "entry", at(15, 0)), 185.0, 180.0)
    ctx.apply_fill(o, 0.20, at(15, 0, 2))
    ctx, orders = drive(book, q, at(15, 29), at(15, 30, 5), ctx=ctx)
    [(t, c)] = closes(orders)
    assert t == at(15, 30) and ctx.meta[c.id].reason == "time_exit"
    assert c.limit == pytest.approx(0.31 - 0.14)
    assert ctx.trades[key].reason == "time_exit" and ctx.trades[key].closed_at == at(15, 30, 2)


def test_condor_take_profit_on_the_combined_cost():
    book = PremiumBook("10k")
    ctx, orders = drive(book, base(), OPEN, at(10, 1), dly=daily(kind=None))
    [(_, o)] = opens(orders)
    credit = ctx.trades[o.ref].entry
    # each short at 0.30 + credit/4, each long at 0.30: combined close mid = credit / 2
    quotes = base() + leg_quotes(o, at(10, 30), END, 0.30 + credit / 4, 0.30)
    ctx, orders = drive(book, quotes, OPEN, at(10, 31), dly=daily(kind=None))
    [(t, c)] = closes(orders)
    assert t == at(10, 30) and ctx.meta[c.id].reason == "take_profit" and len(c.legs) == 4


# --- replay and report ----------------------------------------------------------------------
def test_replay_reports_the_position_open_at_day_end():
    inp = ReplayInput(DAY, [], ListQuoteSource(base(t1=END)), {"XSP": H}, {}, daily=daily())
    res = run_replay(inp, [PremiumBook("10k"), PremiumBook("1k")])
    [t] = res["premium/10k"].trades
    assert t.key == "premium:20261207:0" and t.closed_at is None and t.reason == "open"
    assert run_replay(inp, [PremiumBook("10k")]) == run_replay(inp, [PremiumBook("10k")])


def test_report_premium_section_states_the_carry():
    from desk.books.report import render
    inp = ReplayInput(DAY, [], ListQuoteSource(base(t1=END)), {"XSP": H}, {}, daily=daily())
    res = run_replay(inp, [PremiumBook("10k")])
    text = render(DAY, [("own", [], res, True)])
    sec = text[text.index("## Own books: premium"):]
    assert "Positions carry across days" in sec and "marked, unrealised" in sec
    marked = sec[sec.index("### Open at replay end"):sec.index("### Decisions")]
    assert "| premium/10k | premium:20261207:0 |" in marked


def test_make_own_books_includes_the_premium_variants():
    from desk.books.report import make_own_books
    books = make_own_books()
    names = [b.account_name for b in books]
    assert names[-4:] == ["premium/10k", "premium/1k", "premium_iv11/10k", "premium_iv11/1k"]
    assert [b.iv_ratio for b in books[-4:]] == [1.2, 1.2, 1.1, 1.1]
    assert all(b.products == ("XSP", "SPY") for b in books[-4:])
    assert (books[-1].tp_keep, books[-1].stop_mult) == (0.50, 2.0)


def test_load_replay_input_reads_spy_daily_bars(tmp_path):
    from desk.books.replay import load_replay_input
    from desk.books.store import BooksStore
    from desk.channels import ChannelStore
    cdb = str(tmp_path / "channels.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    from tests.books.test_own_rc_fade import sessions_from
    bars = [DailyBar(d, 1, 2, 0, 1) for d in sessions_from(date(2026, 8, 1), 70)]
    store.add_daily_bars("SPY", bars)
    store.add_daily_bars("$XSP", bars)
    inp = load_replay_input(store, cdb, DAY)
    assert inp.daily["SPY"] == bars[-60:] and inp.daily["$XSP"] == bars[-60:]


def test_governor_checks_the_condors_call_side_too():
    from desk.books.account import VARIANTS
    from desk.books.governor import Proposal, check_entry
    acct = SimAccount("premium/10k", VARIANTS["10k"])
    acct.start_day(10000.0)
    legs = [Leg(occ_schwab("XSP", EXP, "C", 699), "sell"),
            Leg(occ_schwab("XSP", EXP, "C", 701), "buy")]
    o = Order("x", acct.name, legs, 0.30, True, at(10, 0), at(10, 10), "open", "k0")
    acct.submit(o, 175.0, 170.0)
    condor = [Leg(occ_schwab("XSP", EXP, r, k), s) for r, k, s in
              (("P", 673, "sell"), ("P", 671, "buy"), ("C", 699, "sell"), ("C", 701, "buy"))]
    p = Proposal("k1", "XSP", "P", 673, 671, EXP, condor, 150.0, 145.0, False,
                 (("C", 699, 701),))
    assert "overlap_short_strike" in check_entry(acct, p, at(10, 30), {}, [], {}).reasons
    p = Proposal("k1", "XSP", "P", 673, 671, EXP, condor[:2], 150.0, 145.0, False)
    assert check_entry(acct, p, at(10, 30), {}, [], {}).reasons == ()



# --- fix round 1 ----------------------------------------------------------------------------
def _ctx_at(book, day, cal=()):
    ctx = BookCtx(SimAccount(book.account_name, book.limits), shared([], day, cal))
    ctx.account.start_day(10000.0)
    book._state(ctx)["trackers"]["XSP"].update(at(9, 31, day=day), H)
    return ctx


def test_farthest_event_free_expiry_is_chosen():
    # Tue Dec 8, CPI Thu Dec 10 08:30: Dec 14, 11 and 10 span it; Dec 9 is event-free
    book = PremiumBook("10k")
    tue = date(2026, 12, 8)
    cpi = Event(date(2026, 12, 10), time(8, 30), "CPI")
    plan = book.decide("XSP", at(10, 0, day=tue), H, _ctx_at(book, tue, [cpi]))
    assert plan.expiry == date(2026, 12, 9)
    assert book.decide("XSP", at(10, 0, day=tue), H, _ctx_at(book, tue)).expiry == \
        date(2026, 12, 14)


def test_event_tomorrow_blocks_every_expiry_and_is_logged():
    book = PremiumBook("10k")
    ctx = _ctx_at(book, DAY, [Event(date(2026, 12, 8), time(8, 30), "CPI")])
    assert book.decide("XSP", at(10, 0), H, ctx) is None
    assert codes(ctx) == [(at(10, 0), ("event_in_life",))]


def test_condor_needs_the_credit_floor_on_each_side():
    # call wings priced near zero: the 699/701 side is under 0.10 though the total is not
    cheap = {("C", k): SIG * 0.35 for k in range(690, 707)}
    quotes = base(override=cheap)
    by = {q.symbol: q for q in quotes}

    def mid(r, k):
        q = by[occ_schwab("XSP", EXP, r, k)]
        return (q.bid + q.ask) / 2
    assert mid("C", 699) - mid("C", 701) < 0.10
    assert (mid("P", 673) - mid("P", 671)) + (mid("C", 699) - mid("C", 701)) >= 0.10
    ctx, orders = drive(PremiumBook("10k"), quotes, OPEN, at(10, 1), dly=daily(kind=None))
    assert opens(orders) == []
    assert codes(ctx) == [(at(10, 0), ("credit_too_small",))]


def test_slot_without_a_live_spot_logs_no_spot():
    quotes = (spot_path(PATH[:3], end=at(9, 50, 1)) + spot_path([(at(10, 0, 30), H)])
              + chain(at(10, 0), at(10, 40)))
    ctx, orders = drive(PremiumBook("10k", products=("XSP",)), quotes, OPEN, at(10, 31))
    assert codes(ctx, no_spot=True)[0] == (at(10, 0), ("no_spot",))
    assert [t for t, _ in opens(orders)] == [at(10, 30)]


@pytest.mark.parametrize("now, expiry", [
    (datetime(2026, 12, 7, 10, 0, tzinfo=ET), date(2026, 12, 11)),     # Mon 10:00 -> Fri
    (datetime(2026, 12, 7, 15, 0, tzinfo=ET), date(2026, 12, 11)),     # Mon 15:00 -> Fri
    (datetime(2026, 12, 4, 10, 0, tzinfo=ET), date(2026, 12, 10)),     # Fri -> Thu
])
def test_iv_rv_ratio_is_one_for_a_straddle_fair_to_rv(now, expiry):
    """A straddle priced at exactly RV (both on trading time, sqrt(252)) gives a ratio ~1.00."""
    rv = 0.15
    day = now.date()
    end = datetime.combine(day, time(16, 15), ET)
    tau = trading_year_fraction(now, expiry, "XSP")
    quotes = spot_path([(datetime.combine(day, time(9, 30), ET), H), (now, H)], end=end)
    for k in range(round(H) - 20, round(H) + 21):
        for right in ("C", "P"):
            s = rv if abs(k - H) <= 3 else rv * 0.8
            p = bs_price(right, H, k, tau, RISK_FREE, s)
            quotes.append(Quote(occ_schwab("XSP", expiry, right, k), now,
                                max(round(p - 0.01, 6), 0.0), round(p + 0.01, 6),
                                seen_first=now, seen_last=end))
    book = PremiumBook("10k", iv_ratio=0.5, products=("XSP",))
    dly = {"$XSP": bars_for(closes_for(rv, "bull"))}
    ctx, orders = drive(book, quotes, datetime.combine(day, time(9, 30), ET),
                        now + timedelta(seconds=1), day=day, dly=dly)
    [(_, o)] = opens(orders)
    assert o.legs[0].symbol[6:12] == f"{expiry:%y%m%d}"
    assert ctx.own["why"][o.ref]["iv_ratio"] == pytest.approx(1.0, abs=0.02)


def test_entry_record_carries_the_spec_why_line():
    from desk.books.live import entry_text
    ctx, orders = drive(PremiumBook("1k"), base(), OPEN, at(10, 1))
    e = ctx.own["entries"]["premium:20261207:0"]
    assert e["why"] == ("IV 1.35x realised (>= 1.20), trend up; spot 686.2, EM 12.8 -> put "
                        "bound min(673.4, day low 682.0) = 673.4; 673 <= 673.4")
    assert e["take_profit"] == pytest.approx(math.ceil(round(e["limit"] * 50, 6)) / 100)
    assert e["stop"] == pytest.approx(round(2 * e["limit"], 2))
    text = entry_text("premium/1k", "premium:20261207:0", e, DAY)
    lines = text.splitlines()
    assert lines[0] == ("[premium/1k] PAPER live-sized  #premium:20261207:0  XSP bull put  "
                        "exp 2026-12-11")
    assert lines[1] == "SELL 673P / BUY 672P   qty 1"
    assert lines[4].endswith("Time exit: 12/10 15:30 ET")
    assert lines[5] == "Multi-day: carried to later days until its exit or expiry."
    assert lines[6] == "Why: " + e["why"]
