from collections import Counter, namedtuple
from datetime import date, timedelta

import pandas as pd

from desk.backtest import run as R
from desk.backtest.construct import Skip
from desk.backtest.metrics import summarize
from desk.backtest.simulate import TradeResult
from desk.setups.candidates import Candidate
from desk.setups.signal import Signal

D0 = date(2026, 3, 2)


def d(n):
    return D0 + timedelta(days=n)


def trade(entry, exit_, pnl, ticker="AAA", max_loss=70.0, marks=(), cid="c"):
    return TradeResult(ticker, cid, "put_credit", d(entry), d(exit_), "target", pnl, max_loss,
                       tuple((d(k), v) for k, v in marks))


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
    ts = [trade(0, 5, 10, "A"), trade(0, 5, 10, "B"), trade(0, 5, 10, "C")]
    r = R.portfolio(ts)
    assert r.taken == 2
    assert r.blocked == Counter(open_risk_cap=1)
    assert r.final_equity == 520.0


def test_portfolio_daily_loss_blocks_rest_of_day():
    ts = [trade(0, 1, -75.0, "A", max_loss=75.0, marks=[(1, -75.0)]),
          trade(1, 3, 5.0, "B", max_loss=10.0),
          trade(1, 3, 5.0, "C", max_loss=10.0),
          trade(2, 3, 5.0, "D", max_loss=10.0)]
    r = R.portfolio(ts)
    assert r.blocked == Counter(daily_loss_limit=2)  # B and C, both on the loss day
    assert r.taken == 2  # A, and D the next day


def test_portfolio_open_mark_counts_toward_daily_loss():
    ts = [trade(0, 5, -75.0, "A", max_loss=75.0, marks=[(1, -75.0)]),
          trade(1, 3, 5.0, "B", max_loss=10.0)]
    r = R.portfolio(ts)
    assert r.blocked == Counter(daily_loss_limit=1)


def test_portfolio_kill_switch_trips_and_stays():
    def t(e, x, pnl, tk, ml=50.0):
        return trade(e, x, pnl, tk, max_loss=ml)

    ts = [t(0, 1, -60.0, "A"), t(2, 3, -60.0, "B"), t(4, 5, -60.0, "C"),
          t(6, 7, 100.0, "D"), t(8, 9, 1.0, "E")]
    r = R.portfolio(ts)
    assert r.kill_switch_day == d(5)  # equity 320 <= 0.75 * 500 once C settles
    assert r.taken == 3
    assert r.blocked["kill_switch"] == 2  # D, and E even though nothing recovered
    assert r.peak_equity == 500.0
    assert r.final_equity == 320.0
    assert r.max_drawdown_frac == 180 / 500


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
    r = R.portfolio([trade(0, 5, -50.0, "A", max_loss=50.0, marks=[(1, -130.0)])])
    assert r.kill_switch_day == d(1)  # 500 - 130 = 370 <= 375, no further entries
    assert r.taken == 1


def test_portfolio_blocks_duplicate_underlying():
    r = R.portfolio([trade(0, 5, 1.0, "A", max_loss=20.0), trade(1, 3, 1.0, "A", max_loss=20.0)])
    assert r.taken == 1
    assert r.blocked == Counter(duplicate_underlying=1)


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
