from collections import Counter, namedtuple
from datetime import date, timedelta

import pandas as pd
import pytest

from desk.backtest import run as R
from desk.backtest.construct import Skip
from desk.backtest.limits import OWNER_EQUITY
from desk.backtest.metrics import summarize
from desk.backtest.simulate import TradeResult
from desk.setups.candidates import Candidate
from desk.setups.signal import Signal

D0 = date(2026, 3, 2)


def d(n):
    return D0 + timedelta(days=n)


def trade(entry, exit_, pnl, ticker="AAA", unit_ml=1250.0, marks=(), cid="c", qty=1,
          direction="bull", unit_cost=0.0, structure="put_credit", max_qty=None):
    """pnl and marks are for the trade's own qty; portfolio() re-sizes them."""
    return TradeResult(ticker, cid, structure, d(entry), d(exit_), "target", pnl,
                       unit_ml * qty, tuple((d(k), v) for k, v in marks), qty=qty,
                       unit_max_loss=unit_ml, direction=direction, unit_cost=unit_cost,
                       max_qty=max_qty)


def sig(day, ticker="AAA"):
    return Signal(ticker, day, "s", "bull", "put_credit", None, None, None, None, None, 1.0, "")


def make_ctx(days=10, tickers=("AAA",)):
    idx = pd.DatetimeIndex([pd.Timestamp(d(i)) for i in range(days)])
    frame = pd.DataFrame({"close": 1.0}, index=idx)
    f = pd.Series(1.0, index=idx)
    return R.Context(None, None, None, {}, {t: frame for t in tickers},
                     {t: frame for t in tickers}, {t: f for t in tickers})


CAND = Candidate("s", (), (("buffer_atr", 0), ("dte", 38)))
FakePos = namedtuple("FakePos", "tag entry_day expiry")


def fake_pos(e):
    return FakePos("pos", e, e + timedelta(days=3))


def patch(monkeypatch, signals, builder=None, sim=None):
    monkeypatch.setattr(R, "scan", lambda df, t, c: signals)
    monkeypatch.setattr(R, "build", builder or (lambda s, e, *a, **k: fake_pos(e)))
    monkeypatch.setattr(R, "simulate", sim or (lambda pos, *a: trade((pos[1] - D0).days,
                                                                     (pos[1] - D0).days + 3, 5.0)))


def test_signal_level_no_self_stacking(monkeypatch):
    # signals day 0 (entry 1, exit 4), day 2 (entry 3: still open), day 4 (entry 5: ok)
    patch(monkeypatch, [sig(d(0)), sig(d(2)), sig(d(4))])
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1), d(5)]
    assert not skips


def test_signal_level_counts_skips(monkeypatch):
    def builder(s, e, *a, **k):
        return Skip("no_expiry") if s.day == d(0) else fake_pos(e)

    def sim(pos, *a):
        if pos[1] == d(5):
            raise ValueError("no days")
        return trade((pos[1] - D0).days, (pos[1] - D0).days + 1, 1.0)

    patch(monkeypatch, [sig(d(0)), sig(d(2)), sig(d(4)), sig(d(9))], builder, sim)
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert len(trades) == 1
    assert skips == Counter(no_expiry=1, no_days_after_entry=2)


def test_signal_level_scan_memoized_across_construction_params(monkeypatch):
    calls = []
    monkeypatch.setattr(R, "scan", lambda df, t, c: calls.append(c) or [])
    ctx = make_ctx()
    c2 = Candidate("s", (), (("buffer_atr", 0.5), ("dte", 30)))
    R.signal_level(CAND, ["AAA"], d(0), d(9), ctx)
    R.signal_level(c2, ["AAA"], d(0), d(9), ctx)
    assert len(calls) == 1
    R.signal_level(Candidate("s", (), (("buffer_atr", 0), ("dte", 38), ("x", 1))),
                   ["AAA"], d(0), d(9), ctx)
    assert len(calls) == 2


def test_portfolio_blocks_over_open_risk():
    # Each trade risks 1250 = 5% of 25000; 30% open risk fits six, the seventh is blocked.
    ts = [trade(0, 5, 10.0, tk) for tk in "ABCDEFG"]
    r = R.portfolio(ts)
    assert r.taken == 6
    assert r.blocked == Counter(open_risk_cap=1)
    assert r.final_equity == 25_060.0
    assert r.return_pct == pytest.approx(60 / 25_000)


def test_portfolio_daily_loss_blocks_rest_of_day():
    ts = [trade(0, 1, -1250.0, "A", marks=[(1, -1250.0)]),
          trade(1, 3, 5.0, "B", unit_ml=100.0),
          trade(1, 3, 5.0, "C", unit_ml=100.0),
          trade(2, 3, 5.0, "D", unit_ml=100.0)]
    r = R.portfolio(ts)
    # Day 1: equity 23750, realised -1250 <= -0.05 * 23750 = -1187.5.
    assert r.blocked == Counter(daily_loss_limit=2)  # B and C, both on the loss day
    assert r.taken == 2  # A, and D the next day
    # D sized on 23750: floor(1187.5 / 100) = 11 units -> 55.
    assert r.final_equity == pytest.approx(25_000 - 1250 + 55)


def test_portfolio_open_mark_counts_toward_daily_loss():
    ts = [trade(0, 5, -1000.0, "A", marks=[(1, -1300.0)]),
          trade(1, 3, 5.0, "B", unit_ml=100.0)]
    r = R.portfolio(ts)
    assert r.blocked == Counter(daily_loss_limit=1)  # -1300 <= -1250


def test_portfolio_kill_switch_trips_and_stays():
    ts = [trade(0, 1, -1100.0, tk) for tk in "ABCDEF"]  # 6 x -1100: equity 18400
    ts += [trade(2, 3, 1.0, "G", unit_ml=10.0), trade(4, 5, 500.0, "H", unit_ml=10.0)]
    r = R.portfolio(ts)
    assert r.kill_switch_day == d(1)  # 18400 <= 0.75 * 25000 = 18750
    assert r.taken == 6
    assert r.blocked == Counter(kill_switch=2)  # G, and H even though nothing recovered
    assert r.peak_equity == 25_000.0
    assert r.final_equity == 18_400.0
    assert r.max_drawdown_frac == pytest.approx(6600 / 25_000)
    assert r.return_pct == pytest.approx(-6600 / 25_000)


def test_kill_switch_beats_unaffordable():
    ts = [trade(0, 1, -1100.0, tk) for tk in "ABCDEF"] + [trade(2, 3, 1.0, "G")]
    r = R.portfolio(ts)  # G (1250/unit) is also unaffordable at 18400, but kill comes first
    assert r.blocked == Counter(kill_switch=1)


def test_summarize_win_is_net_positive():
    m = summarize([trade(0, 1, 0.50), trade(1, 2, -0.01),
                   TradeResult("A", "c", "put_credit", date(2025, 6, 1), date(2025, 6, 5),
                               "t", 2.0, 10.0, ())])
    assert (m.n, m.wins) == (3, 2)
    assert m.win_rate == 2 / 3
    assert m.pnl_by_year == {2025: 2.0, 2026: 0.49}
    assert m.worst == -0.01 and m.avg_loss == -0.01 and m.avg_win == 1.25
    assert summarize([]).n == 0


def test_kill_switch_detected_without_later_entry():
    # Stock with a $10 stop at $100: min(1250 / 10, 25000 / 100) = 125 shares.
    # A $60 gap marks -7500: 17500 <= 18750.
    s = trade(0, 5, -60.0, "A", unit_ml=10.0, unit_cost=100.0, marks=[(1, -60.0)])
    r = R.portfolio([s])
    assert r.kill_switch_day == d(1)
    assert r.taken == 1
    assert r.final_equity == pytest.approx(25_000 - 7500)


def test_resize_uses_entry_day_equity():
    a = trade(0, 1, -1000.0, "A", unit_ml=125.0, qty=10)  # q = 1250/125 = 10, s = 1
    c = trade(0, 5, 3000.0, "C", unit_ml=125.0, qty=10)   # open until day 5: not in equity
    b = trade(2, 3, 60.0, "B", unit_ml=125.0, qty=3)      # 20 per unit
    r = R.portfolio([a, b, c])
    # Day 2 equity = 25000 - 1000 = 24000 (C's +3000 is future) -> q = floor(1200/125) = 9,
    # s = 9/3 = 3 -> B pnl 180. Had C leaked in, equity 27000 -> q = floor(1350/125) = 10,
    # B pnl 200, final 27200.
    assert r.taken == 3
    assert r.final_equity == pytest.approx(25_000 - 1000 + 180 + 3000)


def test_scaled_pnl_bounds():
    # 300/unit -> q = floor(1250/300) = 4, s = 4/2 = 2: mark -1180, then pnl -800.
    t = trade(0, 3, -400.0, "A", unit_ml=300.0, qty=2, marks=[(1, -590.0), (2, -100.0)])
    r = R.portfolio([t])
    assert r.final_equity == pytest.approx(24_200.0)
    assert r.max_drawdown_frac == pytest.approx(1180 / 25_000)
    assert r.max_drawdown_frac * 25_000 <= 0.05 * 25_000  # worst scaled mark within 5%
    # Full loss is bounded by the scaled worst case.
    full = R.portfolio([trade(0, 3, -600.0, "A", unit_ml=300.0, qty=2)])
    assert full.final_equity == pytest.approx(25_000 - 1200)
    # Stock: tight $1 stop on a $200 share -> min(1250, 125) = 125 shares, not 1250.
    s = trade(0, 3, -10.0, "S", unit_ml=1.0, unit_cost=200.0, qty=10)  # -1/share
    assert R.portfolio([s]).final_equity == pytest.approx(25_000 - 125)


def test_ticker_risk_cap_allows_two_blocks_third():
    ts = [trade(0, 9, 10.0, "AAA"), trade(1, 9, 10.0, "AAA"), trade(2, 9, 10.0, "AAA"),
          trade(2, 9, 10.0, "BBB")]
    r = R.portfolio(ts)
    # 1250 + 1250 = 2500 = 10% fits; a third 1250 would be 3750 > 2500.
    assert r.taken == 3
    assert r.blocked == Counter(ticker_risk_cap=1)


def test_conflicting_position_blocked_condor_exempt():
    ts = [trade(0, 5, 1.0, "AAA", unit_ml=500.0),                      # bull, q=2 -> 1000
          trade(1, 3, 1.0, "AAA", unit_ml=500.0, direction="bear"),    # conflicts with bull
          trade(2, 4, 1.0, "AAA", unit_ml=500.0, direction="neutral",
                structure="iron_condor"),                               # condor: no conflict
          trade(6, 7, 1.0, "AAA", unit_ml=500.0, direction="bear"),    # bull exited day 5
          trade(0, 5, 1.0, "BBB", unit_ml=500.0, direction="neutral",
                structure="iron_condor"),
          trade(1, 5, 1.0, "BBB", unit_ml=500.0, direction="bear"),    # vs condor: fine
          trade(0, 5, 1.0, "CCC", unit_ml=500.0, direction="bear"),
          trade(1, 3, 1.0, "CCC", unit_ml=500.0)]                     # bull vs open bear
    r = R.portfolio(ts)
    assert r.blocked == Counter(conflicting_position=2)
    assert r.taken == 6


def test_stock_cash_limit_across_positions():
    ts = [trade(0, 5, 2.0, "A", unit_ml=20.0, unit_cost=300.0),  # min(62, 83) = 62 sh, 18600
          trade(1, 5, 1.0, "B", unit_ml=10.0, unit_cost=100.0),  # 125 by limit; cash 6400 -> 64
          trade(2, 5, 1.0, "C", unit_ml=10.0, unit_cost=100.0),  # no cash left
          trade(2, 5, 10.0, "D")]                                 # option collateral: none left
    r = R.portfolio(ts)
    assert r.blocked == Counter(cash_limit=2)
    assert r.taken == 2
    assert r.final_equity == pytest.approx(25_000 + 62 * 2 + 64 * 1)  # B not 125 sh


def test_owner_view_counts_unaffordable():
    ts = [trade(0, 3, 30.0, "A", unit_ml=300.0),                   # 2000: 100/300 -> 0
          trade(0, 3, 10.0, "B", unit_ml=50.0),                    # 2000: 2 units
          trade(0, 3, 100.0, "C", unit_ml=5.0, unit_cost=3000.0)]  # 2000: 2000/3000 -> 0
    notional = R.portfolio(ts)
    # 25000: A 4 units (120, $1,200 collateral), B 25 (250, $1,250), C min(250, 8) = 8 by
    # equity but only 22,550 / 3000 = 7 shares of free cash (700).
    assert notional.taken == 3 and notional.blocked == Counter()
    assert notional.final_equity == pytest.approx(26_070.0)
    owner = R.portfolio(ts, start_equity=OWNER_EQUITY)
    assert owner.taken == 1
    assert owner.blocked == Counter(unaffordable=2)
    assert owner.final_equity == pytest.approx(2020.0)
    assert owner.return_pct == pytest.approx(0.01)
    # A trade with no defined unit risk is never sized.
    assert R.portfolio([trade(0, 1, 5.0, unit_ml=0.0)]).blocked == Counter(unaffordable=1)


def test_signal_level_excludes_entries_outside_window(monkeypatch):
    patch(monkeypatch, [sig(d(0)), sig(d(4)), sig(d(8))])  # entries d1, d5, d9
    trades, skips = R.signal_level(CAND, ["AAA"], d(2), d(6), make_ctx())
    assert [t.entry_day for t in trades] == [d(5)]
    assert not skips


def test_signal_level_missing_entry_bar_is_its_own_skip(monkeypatch):
    from desk.backtest.simulate import MissingEntryBar

    def sim(pos, *a):
        raise MissingEntryBar("no close")

    patch(monkeypatch, [sig(d(0))], sim=sim)
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert trades == [] and skips == Counter(no_entry_bar=1)


def test_split_in_window_skips_entry():
    ctx = make_ctx(days=14)
    idx = ctx.factors["AAA"].index
    # 2:1 split effective d(6): raw = 2 x adjusted before it, 1 x after.
    ctx.factors["AAA"] = pd.Series([2.0 if ts < pd.Timestamp(d(6)) else 1.0 for ts in idx], index=idx)
    assert R.split_in_window(ctx.factors["AAA"], d(4), d(8))
    assert not R.split_in_window(ctx.factors["AAA"], d(6), d(12))
    assert not R.split_in_window(ctx.factors["AAA"], d(0), d(5))
    small = pd.Series([1.0 if ts < pd.Timestamp(d(6)) else 1.009 for ts in idx], index=idx)
    assert not R.split_in_window(small, d(0), d(12))  # an ordinary dividend drift


def test_signal_level_skips_split_in_window(monkeypatch):
    ctx = make_ctx(days=14)
    idx = ctx.factors["AAA"].index
    ctx.factors["AAA"] = pd.Series([2.0 if ts < pd.Timestamp(d(6)) else 1.0 for ts in idx], index=idx)
    # entries d1 (window d1..d4: clean), d5 (d5..d8: split on d6), d9 (clean)
    patch(monkeypatch, [sig(d(0)), sig(d(4)), sig(d(8))])
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(13), ctx)
    assert [t.entry_day for t in trades] == [d(1), d(9)]
    assert skips == Counter(split_in_window=1)


def test_same_level_consecutive_days_is_one_instance(monkeypatch):
    # three detections at the same level while the first trade (entry d1, exit d4) is open
    patch(monkeypatch, [sig(d(0)), sig(d(1)), sig(d(2))])
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1)]
    assert not skips


def test_new_level_is_new_instance(monkeypatch):
    def lvl(day, floor):
        return Signal("AAA", day, "s", "bull", "put_credit", floor, None, None, None, None, 1.0, "")

    # d1 trade open until d4; floor moves 100 -> 100.4 (same) -> 101 (> 0.5 ATR: new instance)
    patch(monkeypatch, [lvl(d(0), 100.0), lvl(d(1), 100.4), lvl(d(2), 101.0)])
    trades, _ = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1), d(3)]


def test_same_level_after_exit_is_new_instance(monkeypatch):
    patch(monkeypatch, [sig(d(0)), sig(d(4))])  # entry d1 exits d4; entry d5 > exit
    trades, _ = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1), d(5)]


def test_skipped_instance_still_counts_as_instance(monkeypatch):
    patch(monkeypatch, [sig(d(0)), sig(d(1)), sig(d(2))],
          builder=lambda s, e, *a, **k: Skip("no_expiry"))
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert trades == [] and skips == Counter(no_expiry=1)


def test_stock_candidate_routes_to_stock_builder(monkeypatch):
    calls = []
    monkeypatch.setattr(R, "scan", lambda df, t, c: [sig(d(0))])
    monkeypatch.setattr(R, "build", lambda *a, **k: calls.append("option"))
    monkeypatch.setattr(R, "simulate", lambda *a, **k: calls.append("option"))

    def bs(s, e, raw_df, factor, equity, earnings, candidate_id):
        calls.append(("build_stock", equity, candidate_id))
        return fake_pos(e)

    monkeypatch.setattr(R, "build_stock", bs)
    monkeypatch.setattr(R, "simulate_stock", lambda pos, raw_df: trade(1, 4, 5.0))
    cand = Candidate("s", (), (), "stock")
    ctx = make_ctx()
    ctx.equity = 1234.0
    trades, skips = R.signal_level(cand, ["AAA"], d(0), d(9), ctx)
    assert len(trades) == 1 and not skips
    assert calls == [("build_stock", 1234.0, cand.id)]


def test_stock_candidate_skips_non_bullish(monkeypatch):
    bear = Signal("AAA", d(0), "s", "bear", "call_credit", None, None, None, None, None, 1.0, "")
    monkeypatch.setattr(R, "scan", lambda df, t, c: [bear])
    trades, skips = R.signal_level(Candidate("s", (), (), "stock"), ["AAA"], d(0), d(9), make_ctx())
    assert trades == [] and skips == Counter(not_bullish=1)


def test_resize_never_exceeds_liquidity_cap():
    # Built at 1 contract because only 1 traded on entry day; at $25k the limit alone
    # would give floor(1250 / 100) = 12, i.e. +$600 instead of +$50.
    capped = trade(0, 1, 50.0, "A", unit_ml=100.0, max_qty=1)
    r = R.portfolio([capped])
    assert r.final_equity == pytest.approx(25_050.0)
    # After equity compounds upward (a +$5000 win first), the cap still holds.
    win = trade(0, 2, 5000.0, "B", unit_ml=1250.0)
    later = trade(3, 4, 50.0, "C", unit_ml=100.0, max_qty=1)
    r = R.portfolio([win, later])
    assert r.taken == 2 and r.final_equity == pytest.approx(30_050.0)
    # A cap above the limit's quantity does not bind; no cap (stocks) is unlimited.
    loose = trade(0, 1, 50.0, "A", unit_ml=100.0, max_qty=40)
    assert R.portfolio([loose]).final_equity == pytest.approx(25_000 + 12 * 50)
    assert R._units(trade(0, 1, 1.0, unit_ml=100.0, max_qty=3), 1_000_000.0) == 3


def test_cash_check_counts_option_collateral():
    # No margin: a $1,200 put credit's worst case is cash set aside, like stock cost.
    stock = trade(0, 9, 1.0, "S", unit_ml=1.0, unit_cost=100.0)    # 250 sh = $25,000 cash
    put = trade(1, 5, 10.0, "P", unit_ml=1200.0)                   # needs $1,200 collateral
    r = R.portfolio([stock, put])
    assert r.taken == 1 and r.blocked == Counter(cash_limit=1)
    # Option first: the stock gets what the collateral leaves, 23,800 / 100 = 238 shares.
    put0 = trade(0, 9, 10.0, "P", unit_ml=1200.0)
    stock1 = trade(1, 9, 1.0, "S", unit_ml=1.0, unit_cost=100.0)
    r = R.portfolio([put0, stock1])
    assert r.taken == 2 and r.final_equity == pytest.approx(25_000 + 10 + 238)
    # Enough free cash: stock min(1250/10, 25000/100) = 125 sh = 12,500 leaves 12,500, and
    # the option's 12 units (1,200) fit.
    opt = trade(1, 9, 1.0, "P", unit_ml=100.0)
    r = R.portfolio([trade(0, 9, 0.0, "S", unit_ml=10.0, unit_cost=100.0), opt])
    assert r.taken == 2 and r.final_equity == pytest.approx(25_000 + 12)
    big = trade(0, 9, 0.0, "S", unit_ml=1.0, unit_cost=100.0)      # 250 sh -> 25,000
    small = trade(0, 9, 0.0, "T", unit_ml=1.0, unit_cost=10.0)     # no cash left
    assert R.portfolio([big, small]).blocked == Counter(cash_limit=1)
    part = trade(0, 9, 0.0, "S", unit_ml=1.0, unit_cost=95.0)      # 263 sh = 24,985 -> 15 free
    tiny = trade(1, 9, 3.0, "P", unit_ml=5.0, qty=1)               # 250 by limit, 3 by cash
    r = R.portfolio([part, tiny])
    assert r.taken == 2 and r.final_equity == pytest.approx(25_000 + 3 * 3)


def test_freed_cash_is_reused_after_exit():
    stock = trade(0, 3, 0.0, "S", unit_ml=1.0, unit_cost=100.0)    # all $25,000 until day 3
    put_blocked = trade(2, 6, 10.0, "P", unit_ml=1200.0)
    put_ok = trade(3, 6, 10.0, "Q", unit_ml=1200.0)                # day 3: the stock has exited
    r = R.portfolio([stock, put_blocked, put_ok])
    assert r.blocked == Counter(cash_limit=1)
    assert r.taken == 2 and r.final_equity == pytest.approx(25_010.0)


def lvl_sig(day, floor, ticker="AAA"):
    return Signal(ticker, day, "s", "bull", "put_credit", floor, None, None, None, None, 1.0, "")


def test_pre_window_instance_still_dedups_window_detections(monkeypatch):
    built = []

    def builder(s, e, *a, **k):
        built.append(e)
        return fake_pos(e)

    # d0 -> entry d1 (before start d2), open until d4. d2 re-detects the same level
    # (entry d3, still open): the same instance, not a new held-out trade. d3 is a new
    # level (> 0.5 ATR away): a new instance inside the window.
    patch(monkeypatch, [lvl_sig(d(0), 100.0), lvl_sig(d(2), 100.2), lvl_sig(d(3), 101.0)],
          builder)
    trades, skips = R.signal_level(CAND, ["AAA"], d(2), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(4)]
    assert not skips
    assert built[0] == d(1)  # the pre-window instance was built (and simulated) for its exit


def test_pre_window_skipped_instance_suppresses_its_window_recurrence(monkeypatch):
    # Skipped before start (entry d1), recurs the next trading day (entry d2 = start):
    # the same skipped instance, so neither a trade nor a skip is recorded in the window.
    patch(monkeypatch, [sig(d(0)), sig(d(1))], builder=lambda s, e, *a, **k: Skip("no_expiry"))
    trades, skips = R.signal_level(CAND, ["AAA"], d(2), d(9), make_ctx())
    assert trades == [] and skips == Counter()


def test_pre_window_exit_frees_the_level_for_the_window(monkeypatch):
    # Entered d1 before start, exited d4: the same level detected again with entry d5 is new.
    patch(monkeypatch, [sig(d(0)), sig(d(4))])
    trades, skips = R.signal_level(CAND, ["AAA"], d(3), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(5)] and not skips


def test_skipped_instance_then_gap_is_a_new_instance(monkeypatch):
    # Skipped at entry d1; the same level next detected with entry d4 is not the next
    # trading day after d1 (gap), so it is a new instance and a second skip.
    patch(monkeypatch, [sig(d(0)), sig(d(3))], builder=lambda s, e, *a, **k: Skip("no_expiry"))
    trades, skips = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert trades == [] and skips == Counter(no_expiry=2)


def test_new_level_measured_from_the_instances_first_level(monkeypatch):
    # Drift of 0.4 ATR a day while the d1 trade is open (exit d4). Each step is under
    # 0.5 ATR, but 100.8 is 0.8 from the instance's first level 100: a new instance at
    # entry d3. 101.2 is 0.4 from that new instance's first level (100.8): the same.
    patch(monkeypatch, [lvl_sig(d(0), 100.0), lvl_sig(d(1), 100.4), lvl_sig(d(2), 100.8),
                        lvl_sig(d(3), 101.2)])
    trades, _ = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1), d(3)]


def condor_sig(day, floor, ceiling):
    return Signal("AAA", day, "s", "neutral", "iron_condor", floor, ceiling, None, None, None,
                  1.0, "")


def test_condor_level_is_the_pair_and_either_side_counts(monkeypatch):
    assert R._level(condor_sig(d(0), 100.0, 110.0)) == (100.0, 110.0)
    assert R._level(Signal("AAA", d(0), "s", "bear", "call_credit", None, 110.0, None, None,
                           None, 1.0, "")) == (110.0,)
    assert R._levels_differ((100.0, 110.0), (100.0, 110.6), 1.0)      # ceiling moved
    assert R._levels_differ((100.0, 110.0), (100.6, 110.0), 1.0)      # floor moved
    assert not R._levels_differ((100.0, 110.0), (100.4, 110.4), 1.0)  # neither side > 0.5
    # d0 (100, 110) -> trade d1..d4. d1: ceiling +1 -> new (d2..d5). d2: both +0.3 from
    # (100, 111) -> same. d3: floor +1 from (100, 111) -> new (d4).
    patch(monkeypatch, [condor_sig(d(0), 100.0, 110.0), condor_sig(d(1), 100.0, 111.0),
                        condor_sig(d(2), 100.3, 111.3), condor_sig(d(3), 101.0, 111.0)])
    trades, _ = R.signal_level(CAND, ["AAA"], d(0), d(9), make_ctx())
    assert [t.entry_day for t in trades] == [d(1), d(2), d(4)]


@pytest.mark.parametrize("split_after_entry, skipped", [(20, True), (35, False)])
def test_stock_split_window_is_the_30_day_hold(monkeypatch, split_after_entry, skipped):
    ctx = make_ctx(days=60)
    idx = ctx.factors["AAA"].index
    split = d(1 + split_after_entry)  # entry is d1; the hold ends 30 trading days later, d31
    ctx.factors["AAA"] = pd.Series([2.0 if ts < pd.Timestamp(split) else 1.0 for ts in idx],
                                   index=idx)
    monkeypatch.setattr(R, "scan", lambda df, t, c: [sig(d(0))])
    monkeypatch.setattr(R, "build_stock", lambda s, e, *a, **k: fake_pos(e))
    monkeypatch.setattr(R, "simulate_stock", lambda pos, raw_df: trade(1, 31, 5.0))
    trades, skips = R.signal_level(Candidate("s", (), (), "stock"), ["AAA"], d(0), d(59), ctx)
    if skipped:
        assert trades == [] and skips == Counter(split_in_window=1)
    else:
        assert len(trades) == 1 and not skips


def test_far_pre_window_detection_is_not_built_but_keeps_level_state(monkeypatch):
    built = []

    def builder(s, e, *a, **k):
        built.append(e)
        return fake_pos(e)

    start = d(91)
    # Entered 90 days before start, alone: never built; not consecutive with the window
    # re-detection (entry d92), so that one is a new instance.
    patch(monkeypatch, [sig(d(0)), sig(d(91))], builder)
    trades, skips = R.signal_level(CAND, ["AAA"], start, d(99), make_ctx(days=100))
    assert [t.entry_day for t in trades] == [d(92)] and not skips
    assert built == [d(92)]
    # A chain of daily same-level detections from 90 days before start through start is
    # one instance (consecutive): nothing in the window is counted and nothing is built.
    # After a gap, the same level is a new instance.
    built.clear()
    patch(monkeypatch, [sig(d(k)) for k in range(91)] + [sig(d(93))], builder)
    trades, skips = R.signal_level(CAND, ["AAA"], start, d(99), make_ctx(days=100))
    assert [t.entry_day for t in trades] == [d(94)] and not skips
    assert built == [d(94)]


def test_near_pre_window_detection_is_still_built(monkeypatch):
    built = []

    def builder(s, e, *a, **k):
        built.append(e)
        return fake_pos(e)

    # Entered 59 days before start (inside the 60-day bound): built and simulated, not
    # recorded. Entered 61 days before: not built.
    patch(monkeypatch, [sig(d(29)), sig(d(31))], builder)
    trades, skips = R.signal_level(CAND, ["AAA"], d(91), d(99), make_ctx(days=100))
    assert built == [d(32)] and trades == [] and not skips
