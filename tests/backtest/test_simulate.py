from datetime import date

import pandas as pd
import pytest

from desk.backtest.construct import LegSpec, Position
from desk.backtest.fills import FillModel
from desk.backtest.simulate import simulate

NOFEE = FillModel(slip_abs=0.0, slip_frac=0.0, stale_penalty=0.0, fee_per_contract=0.0)
ENTRY = date(2026, 3, 2)  # Monday
EXPIRY = date(2026, 3, 28)  # Saturday
SP, LP = "XYZ260328P00100000", "XYZ260328P00095000"
SC, LC = "XYZ260328C00110000", "XYZ260328C00115000"


class FakeHistory:
    def __init__(self, bars):
        self.bars, self.calls = bars, []

    def option_bars(self, symbols, start, end):
        self.calls.append((list(symbols), start, end))
        out = {}
        for sym in symbols:
            ser = self.bars.get(sym, {})
            idx = pd.DatetimeIndex([pd.Timestamp(d) for d in ser])
            out[sym] = pd.DataFrame({"close": list(ser.values()), "volume": 1.0}, index=idx)
        return out


def raw(closes):
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d in closes])
    return pd.DataFrame({"close": list(closes.values())}, index=idx)


def put_credit(**kw):
    base = dict(ticker="XYZ", candidate_id="c", structure="put_credit",
                legs=(LegSpec(SP, "sell", "put", 100.0), LegSpec(LP, "buy", "put", 95.0)),
                expiry=EXPIRY, entry_day=ENTRY, entry_net=1.0, width=5.0, max_loss=400.0,
                max_gain=100.0, invalid_below_raw=90.0, invalid_above_raw=None, target_raw=None,
                entry_fees=0.0)
    base.update(kw)
    return Position(**base)


def call_debit(**kw):
    base = dict(ticker="XYZ", candidate_id="c", structure="call_debit",
                legs=(LegSpec(SC, "buy", "call", 110.0), LegSpec(LC, "sell", "call", 115.0)),
                expiry=EXPIRY, entry_day=ENTRY, entry_net=2.0, width=5.0, max_loss=200.0,
                max_gain=300.0, invalid_below_raw=None, invalid_above_raw=None, target_raw=114.0,
                entry_fees=0.0)
    base.update(kw)
    return Position(**base)


D = [date(2026, 3, d) for d in (3, 4, 5, 6)]


def test_credit_take_profit():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.2, D[1]: 0.9}, LP: {ENTRY: 0.5, D[0]: 0.4, D[1]: 0.4}})
    r = simulate(put_credit(), h, raw({d: 105.0 for d in D}), NOFEE)
    assert (r.exit_day, r.exit_reason) == (D[1], "target")  # cost 0.5 <= 0.5*1.0
    assert r.pnl == pytest.approx(50.0)
    assert h.calls == [([SP, LP], ENTRY, EXPIRY)]


def test_credit_money_stop():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 3.0}, LP: {ENTRY: 0.5, D[0]: 0.8}})
    r = simulate(put_credit(), h, raw({d: 101.0 for d in D}), NOFEE)
    assert r.exit_reason == "stop"  # cost 2.2 >= 2.0
    assert r.pnl == pytest.approx(-120.0)


def test_invalidation_beats_profit_on_same_day():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 0.3}, LP: {ENTRY: 0.5, D[0]: 0.1}})
    r = simulate(put_credit(), h, raw({D[0]: 89.0, D[1]: 105.0}), NOFEE)
    assert r.exit_reason == "invalidation"
    assert r.pnl == pytest.approx(80.0)


def test_debit_target_hit():
    h = FakeHistory({SC: {ENTRY: 3.0, D[0]: 3.5, D[1]: 4.0}, LC: {ENTRY: 1.0, D[0]: 1.0, D[1]: 1.0}})
    r = simulate(call_debit(), h, raw({D[0]: 112.0, D[1]: 114.5}), NOFEE)
    assert (r.exit_day, r.exit_reason) == (D[1], "target")
    assert r.pnl == pytest.approx((3.0 - 2.0) * 100)


def test_debit_stop_and_bear_target():
    h = FakeHistory({SC: {ENTRY: 3.0, D[0]: 1.5}, LC: {ENTRY: 1.0, D[0]: 1.0}})
    assert simulate(call_debit(), h, raw({D[0]: 108.0}), NOFEE).exit_reason == "stop"
    pd_ = call_debit(structure="put_debit", target_raw=100.0,
                     legs=(LegSpec(SP, "buy", "put", 100.0), LegSpec(LP, "sell", "put", 95.0)))
    h2 = FakeHistory({SP: {ENTRY: 3.0, D[0]: 3.5}, LP: {ENTRY: 1.0, D[0]: 1.0}})
    assert simulate(pd_, h2, raw({D[0]: 99.0}), NOFEE).exit_reason == "target"


def test_time_exit():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.4}, LP: {ENTRY: 0.5, D[0]: 0.5}})
    pos = put_credit(expiry=date(2026, 3, 9))
    r = simulate(pos, h, raw({D[0]: 105.0, D[1]: 105.0}), NOFEE)
    assert (r.exit_day, r.exit_reason) == (D[0], "time_exit")  # 6 days to expiry <= 7
    assert r.pnl == pytest.approx(10.0)
    r2 = simulate(pos, h, raw({D[0]: 105.0, D[1]: 105.0}), NOFEE, {"time_exit_days": 2})
    assert (r2.exit_day, r2.exit_reason) == (D[1], "data_end")


def test_expiry_settles_intrinsic_last_trading_day():
    fri, mon = date(2026, 3, 27), date(2026, 3, 30)
    h = FakeHistory({SP: {ENTRY: 1.5}, LP: {ENTRY: 0.5}})
    fills = FillModel(fee_per_contract=0.03)
    r = simulate(put_credit(), h, raw({date(2026, 3, 13): 105.0, fri: 90.0, mon: 80.0}),
                 fills, {"time_exit_days": 0})
    assert (r.exit_day, r.exit_reason) == (fri, "expiry")
    # short 100 put and long 95 put at 90: intrinsic 10 - 5 = 5 = width, so loss = (5 - 1) * 100
    assert r.pnl == pytest.approx(-400.0 - 0.0)
    assert r.marks[-1] == (fri, pytest.approx(-400.0))


def test_stale_exit_penalised():
    fresh = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.4}, LP: {ENTRY: 0.5, D[0]: 0.5}})
    stale = FakeHistory({SP: {ENTRY: 1.4}, LP: {ENTRY: 0.5}})
    fm = FillModel(slip_abs=0.0, slip_frac=0.0, stale_penalty=0.05, fee_per_contract=0.0)
    kw = dict(raw_df=raw({D[0]: 105.0}), fills=fm, exit_params={"time_exit_days": 99})
    a = simulate(put_credit(), fresh, **kw)
    b = simulate(put_credit(), stale, **kw)
    # both legs stale: cost to close rises by 0.05 on the short buyback, falls 0.05 on long sale
    assert a.pnl - b.pnl == pytest.approx(0.05 * 2 * 100)


def test_marks_cover_every_day_and_end_at_pnl_before_fees():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.4, D[1]: 1.3, D[2]: 1.2},
                     LP: {ENTRY: 0.5, D[0]: 0.5, D[1]: 0.5, D[2]: 0.5}})
    fm = FillModel(slip_abs=0.0, slip_frac=0.0, stale_penalty=0.0, fee_per_contract=0.03)
    pos = put_credit(entry_fees=0.06)
    r = simulate(pos, h, raw({d: 105.0 for d in D[:3]}), fm,
                 {"time_exit_days": 0, "tp_frac": 0.3})
    # Day 3 cost 0.7 <= 0.3? no; run ends -> data_end at last day
    assert [d for d, _ in r.marks] == D[:3]
    assert r.marks[0][1] == pytest.approx(10.0)
    assert r.marks[-1][1] == pytest.approx(30.0)
    assert r.pnl == pytest.approx(30.0 - 0.06 - 0.06)
