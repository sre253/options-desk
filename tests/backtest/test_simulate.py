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


# ---- bounds: close value clamped to [0, width]; stale days never take profit ----------
def iron_condor(**kw):
    base = dict(ticker="XYZ", candidate_id="c", structure="iron_condor",
                legs=(LegSpec(SP, "sell", "put", 100.0), LegSpec(LP, "buy", "put", 95.0),
                      LegSpec(SC, "sell", "call", 110.0), LegSpec(LC, "buy", "call", 115.0)),
                expiry=EXPIRY, entry_day=ENTRY, entry_net=1.5, width=5.0, max_loss=350.0,
                max_gain=150.0, invalid_below_raw=None, invalid_above_raw=None, target_raw=None,
                entry_fees=0.0)
    base.update(kw)
    return Position(**base)


def test_stale_long_wing_cannot_take_target_or_exceed_max_gain():
    # Short put falls to 0.20 (fresh); the long wing has no bar after entry (stale at 0.50).
    # Unclamped cost to close = 0.20 - 0.50 = -0.30, a fake +$130 on a $100 max gain.
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 0.2, D[1]: 0.2}, LP: {ENTRY: 0.5}})
    r = simulate(put_credit(), h, raw({d: 105.0 for d in D[:2]}), NOFEE, {"time_exit_days": 0})
    assert r.exit_reason == "data_end"  # not "target": every day had a stale leg
    assert r.exit_stale
    assert r.pnl <= put_credit().max_gain + 1e-9
    assert all(m <= put_credit().max_gain + 1e-9 for _, m in r.marks)


def test_target_taken_once_legs_are_fresh_again():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 0.2, D[1]: 0.3}, LP: {ENTRY: 0.5, D[1]: 0.1}})
    r = simulate(put_credit(), h, raw({d: 105.0 for d in D[:3]}), NOFEE, {"time_exit_days": 0})
    assert (r.exit_day, r.exit_reason, r.exit_stale) == (D[1], "target", False)
    assert r.pnl == pytest.approx((1.0 - 0.2) * 100)


def test_stale_day_still_exits_on_stop_and_invalidation():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 3.0}, LP: {ENTRY: 0.5}})
    r = simulate(put_credit(), h, raw({D[0]: 101.0, D[1]: 101.0}), NOFEE)
    assert (r.exit_reason, r.exit_stale) == ("stop", True)  # cost 3.0 - 0.5 = 2.5 >= 2.0
    h2 = FakeHistory({SP: {ENTRY: 1.5}, LP: {ENTRY: 0.5}})
    r2 = simulate(put_credit(), h2, raw({D[0]: 89.0}), NOFEE)
    assert (r2.exit_reason, r2.exit_stale) == ("invalidation", True)


def test_debit_value_never_exceeds_width():
    # Long 110 call marks 8.00, short 115 call stale at 1.00: unclamped value 7 > width 5.
    h = FakeHistory({SC: {ENTRY: 3.0, D[0]: 8.0, D[1]: 8.0}, LC: {ENTRY: 1.0}})
    pos = call_debit(target_raw=None)
    r = simulate(pos, h, raw({d: 120.0 for d in D[:2]}), NOFEE, {"time_exit_days": 0})
    assert r.exit_reason == "data_end"
    assert r.pnl == pytest.approx((5.0 - 2.0) * 100) == pos.max_gain
    assert all(m <= pos.max_gain + 1e-9 for _, m in r.marks)


def test_debit_stale_day_skips_spot_target():
    h = FakeHistory({SC: {ENTRY: 3.0, D[1]: 4.0}, LC: {ENTRY: 1.0, D[0]: 1.0, D[1]: 1.0}})
    r = simulate(call_debit(), h, raw({D[0]: 114.5, D[1]: 114.5}), NOFEE)
    assert (r.exit_day, r.exit_reason) == (D[1], "target")  # D[0]: long leg stale


def test_credit_value_never_negative_for_condor():
    h = FakeHistory({SP: {ENTRY: 1.0, D[0]: 0.05}, LP: {ENTRY: 0.4},
                     SC: {ENTRY: 1.2, D[0]: 0.05}, LC: {ENTRY: 0.3}})
    pos = iron_condor()
    r = simulate(pos, h, raw({D[0]: 105.0}), NOFEE, {"time_exit_days": 0})
    assert r.pnl <= pos.max_gain + 1e-9


def test_iron_condor_expiry_spot_above_call_wing():
    fri = date(2026, 3, 27)
    h = FakeHistory({SP: {ENTRY: 1.0}, LP: {ENTRY: 0.4}, SC: {ENTRY: 1.2}, LC: {ENTRY: 0.3}})
    fills = FillModel(fee_per_contract=0.03)
    pos = iron_condor(entry_fees=fills.fees(4))
    r = simulate(pos, h, raw({fri: 120.0, date(2026, 3, 30): 121.0}), fills, {"time_exit_days": 0})
    assert (r.exit_day, r.exit_reason) == (fri, "expiry")
    # calls 110/115 fully in the money: cost 5 = width; puts worthless. No closing fees.
    assert r.pnl == pytest.approx(-(5.0 - 1.5) * 100 - 0.12)
    assert r.pnl == pytest.approx(-pos.max_loss - pos.entry_fees)


def test_call_debit_expiry_settlement():
    fri = date(2026, 3, 27)
    h = FakeHistory({SC: {ENTRY: 3.0}, LC: {ENTRY: 1.0}})
    pos = call_debit(target_raw=None)
    after = date(2026, 3, 30)
    r = simulate(pos, h, raw({fri: 113.0, after: 113.0}), NOFEE, {"time_exit_days": 0})
    assert (r.exit_day, r.exit_reason) == (fri, "expiry")
    assert r.pnl == pytest.approx((3.0 - 2.0) * 100)  # long 110 worth 3, short 115 worthless
    r2 = simulate(pos, h, raw({fri: 130.0, after: 130.0}), NOFEE, {"time_exit_days": 0})
    assert r2.pnl == pytest.approx(pos.max_gain)  # capped at width
    r3 = simulate(pos, h, raw({fri: 100.0, after: 100.0}), NOFEE, {"time_exit_days": 0})
    assert r3.pnl == pytest.approx(-pos.max_loss)


def test_missing_entry_close_raises():
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.2}, LP: {D[0]: 0.4}})
    with pytest.raises(ValueError, match="entry day"):
        simulate(put_credit(), h, raw({D[0]: 105.0}), NOFEE)


def _random_case(rng):
    structure = rng.choice(["put_credit", "call_credit", "iron_condor", "call_debit", "put_debit"])
    width = rng.choice([1.0, 2.5, 5.0])
    entry_net = round(rng.uniform(0.1, width - 0.05), 2)
    if structure == "put_credit":
        legs = (LegSpec(SP, "sell", "put", 100.0), LegSpec(LP, "buy", "put", 100.0 - width))
    elif structure == "call_credit":
        legs = (LegSpec(SC, "sell", "call", 110.0), LegSpec(LC, "buy", "call", 110.0 + width))
    elif structure == "iron_condor":
        legs = (LegSpec(SP, "sell", "put", 100.0), LegSpec(LP, "buy", "put", 100.0 - width),
                LegSpec(SC, "sell", "call", 110.0), LegSpec(LC, "buy", "call", 110.0 + width))
    elif structure == "call_debit":
        legs = (LegSpec(SC, "buy", "call", 110.0), LegSpec(LC, "sell", "call", 110.0 + width))
    else:
        legs = (LegSpec(SP, "buy", "put", 100.0), LegSpec(LP, "sell", "put", 100.0 - width))
    credit = structure in ("put_credit", "call_credit", "iron_condor")
    fills = FillModel(fee_per_contract=rng.choice([0.0, 0.03, 0.515]))
    pos = Position(
        ticker="XYZ", candidate_id="c", structure=structure, legs=legs, expiry=EXPIRY,
        entry_day=ENTRY, entry_net=entry_net, width=width,
        max_loss=((width - entry_net) if credit else entry_net) * 100,
        max_gain=(entry_net if credit else (width - entry_net)) * 100,
        invalid_below_raw=rng.choice([None, 90.0]), invalid_above_raw=rng.choice([None, 125.0]),
        target_raw=None if credit else rng.choice([None, 95.0, 118.0]),
        entry_fees=fills.fees(len(legs)))
    days = [ts.date() for ts in pd.bdate_range(date(2026, 3, 3), date(2026, 4, 3))]
    n_days = rng.randint(1, len(days))
    spot, closes = 105.0, {}
    for day in days[:n_days]:
        spot *= 1 + rng.gauss(0, 0.03)
        closes[day] = spot
    bars = {}
    for leg in legs:
        px, ser = rng.uniform(0.01, 6.0), {ENTRY: 0.0}
        ser[ENTRY] = round(px, 2)
        for day in days[:n_days]:
            px = max(0.0, px * (1 + rng.gauss(0, 0.4)))
            if rng.random() < 0.6:  # 40% of days stale per leg
                ser[day] = round(px, 2)
        bars[leg.symbol] = ser
    params = {"time_exit_days": rng.choice([0, 7]), "tp_frac": rng.choice([0.3, 0.5]),
              "stop_mult": rng.choice([1.5, 2.0, 3.0])}
    return pos, FakeHistory(bars), raw(closes), fills, params


def test_pnl_always_within_defined_risk_bounds():
    import random
    rng = random.Random(20261105)
    reasons = set()
    for _ in range(400):
        pos, h, raw_df, fills, params = _random_case(rng)
        r = simulate(pos, h, raw_df, fills, params)
        reasons.add(r.exit_reason)
        closing = fills.fees(len(pos.legs))
        lo = -(pos.max_loss + pos.entry_fees + closing) - 1e-6
        assert lo <= r.pnl <= pos.max_gain + 1e-6, (pos.structure, r)
        assert all(-pos.max_loss - 1e-6 <= m <= pos.max_gain + 1e-6 for _, m in r.marks)
    assert {"expiry", "stop", "target", "data_end"} <= reasons


def test_option_pnl_scales_with_qty():
    fees = FillModel(slip_abs=0.0, slip_frac=0.0, stale_penalty=0.0, fee_per_contract=1.0)
    h = FakeHistory({SP: {ENTRY: 1.5, D[0]: 1.2, D[1]: 0.9}, LP: {ENTRY: 0.5, D[0]: 0.4, D[1]: 0.4}})
    one = simulate(put_credit(entry_fees=2.0), h, raw({d: 105.0 for d in D}), fees)
    three = simulate(put_credit(entry_fees=2.0, qty=3), h, raw({d: 105.0 for d in D}), fees)
    assert three.pnl == pytest.approx(3 * one.pnl)
    assert three.marks == tuple((d, 3 * m) for d, m in one.marks)
    assert (three.qty, three.unit_max_loss, three.max_loss) == (3, 400.0, 1200.0)
    assert (three.direction, three.unit_cost) == ("bull", 0.0)
    assert one.max_qty is None  # no liquidity cap recorded on the position
    capped = simulate(put_credit(entry_fees=2.0, qty=3, max_qty=4), h, raw({d: 105.0 for d in D}), fees)
    assert capped.max_qty == 4
    assert one.pnl != 50.0  # fees applied


class QuoteFakeHistory:
    def __init__(self, quotes):
        self.quotes = quotes  # {sym: {day: (close, bid, ask)}}

    def option_bars(self, symbols, start, end):
        out = {}
        for sym in symbols:
            rows = self.quotes.get(sym, {})
            idx = pd.DatetimeIndex([pd.Timestamp(d) for d in rows])
            vals = list(rows.values())
            out[sym] = pd.DataFrame({"close": [v[0] for v in vals], "bid": [v[1] for v in vals],
                                     "ask": [v[2] for v in vals], "volume": 1.0}, index=idx)
        return out


def test_exit_crosses_the_quoted_spread():
    # day 1: buy back short at its ask 0.45, sell long at its bid 0.04 -> cost 0.41 <= 0.5 target
    h = QuoteFakeHistory({SP: {ENTRY: (1.5, 1.45, 1.55), D[0]: (0.43, 0.40, 0.45)},
                          LP: {ENTRY: (0.5, 0.45, 0.55), D[0]: (0.05, 0.04, 0.06)}})
    t = simulate(put_credit(), h, raw({ENTRY: 110.0, D[0]: 112.0, D[1]: 112.0}), FillModel(fee_per_contract=0.0))
    assert t.exit_reason == "target"
    assert t.pnl == pytest.approx((1.0 - (0.45 - 0.04)) * 100)
