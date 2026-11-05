from datetime import date

import pandas as pd
import pytest

from desk.backtest.calendar import EarningsCalendar
from desk.backtest.construct import Position, Skip, build
from desk.backtest.fills import FillModel
from desk.backtest.history import Contract
from desk.broker.alpaca import parse_occ
from desk.setups.signal import Signal

DAY = date(2026, 3, 2)
ENTRY = date(2026, 3, 3)
EXPIRY = date(2026, 4, 2)
TS = pd.Timestamp(ENTRY)
NOFEE = FillModel(slip_abs=0.0, slip_frac=0.0, stale_penalty=0.0, fee_per_contract=0.0)
PARAMS = {"dte": 30, "buffer_atr": 0.0, "candidate_id": "c1"}


def occ(root, expiry, right, strike):
    return f"{root}{expiry:%y%m%d}{'C' if right == 'call' else 'P'}{int(round(strike * 1000)):08d}"


class FakeHistory:
    def __init__(self, strikes, prices, expiries=(EXPIRY,)):
        """prices: {(right, strike): close}; missing means no bar."""
        self._strikes, self._prices, self._exp = strikes, prices, list(expiries)
        self.extra, self.calls = {}, []

    def expiries(self, underlying, start, end):
        return [e for e in self._exp if start <= e <= end]

    def contracts(self, underlying, expiry, right):
        return [Contract(occ(underlying, expiry, right, k), underlying, expiry, right, float(k))
                for k in self._strikes] + list(self.extra.get(right, []))

    def option_bars(self, symbols, start, end):
        self.calls.append(list(symbols))
        out = {}
        for sym in symbols:
            _, _, cp, k = parse_occ(sym)
            px = self._prices.get((cp, k))
            out[sym] = (pd.DataFrame({"close": [px], "volume": [10.0]}, index=[TS])
                        if px is not None else pd.DataFrame({"close": [], "volume": []}))
        return out


def sig(structure="put_credit", **kw):
    base = dict(ticker="XYZ", day=DAY, setup="s", direction="bull", structure=structure,
                floor=100.0, ceiling=110.0, invalid_below=95.0, invalid_above=115.0,
                target=108.0, atr=2.0, note="")
    base.update(kw)
    return Signal(**base)


def frames(factor=1.0, close=105.0):
    idx = pd.DatetimeIndex([TS])
    raw = pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                        "volume": 1.0}, index=idx)
    return raw, pd.Series([factor], index=idx)


def run(signal, hist, params=PARAMS, fills=NOFEE, factor=1.0, close=105.0, **kw):
    raw, fac = frames(factor, close)
    return build(signal, ENTRY, raw, hist, fac, fills, params, **kw)


STRIKES = list(range(90, 121))


def test_put_credit_short_below_floor_and_widest_fitting_width():
    # width1: 0.60-0.10 = 0.50 -> loss $50 fits; width2: 0.60-0.05=0.55 -> $145 no; width3 no
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10, ("put", 98.0): 0.05, ("put", 97.0): 0.04}
    pos = run(sig(), FakeHistory(STRIKES, prices))
    assert isinstance(pos, Position)
    sides = {leg.side: leg.strike for leg in pos.legs}
    assert sides == {"sell": 100.0, "buy": 99.0}
    assert pos.width == 1.0 and pos.max_loss == pytest.approx(50.0)
    assert pos.max_gain == pytest.approx(50.0) and pos.candidate_id == "c1"
    assert pos.expiry == EXPIRY and pos.invalid_below_raw == 95.0 and pos.target_raw == 108.0


def test_widest_fitting_picks_wider_when_it_fits():
    prices = {("put", 100.0): 1.00, ("put", 99.0): 0.50, ("put", 98.0): 0.20, ("put", 97.0): 0.10}
    pos = run(sig(), FakeHistory(STRIKES, prices))
    # w1: net .5 loss 50; w2: net .8 loss 120 no; w3: net .9 loss 210 no
    assert {l.side: l.strike for l in pos.legs}["buy"] == 99.0
    prices = {("put", 100.0): 1.00, ("put", 99.0): 0.60, ("put", 98.0): 0.20}
    pos = run(sig(), FakeHistory(STRIKES, prices))
    # w1: net .4 loss 60 fits; w2: net .8 loss 120 no
    assert pos.width == 1.0


def test_buffer_moves_short_strike_down():
    prices = {("put", 98.0): 0.60, ("put", 97.0): 0.10}
    # buffer = 1.0 * atr 2.0 * factor 1 = 2 -> short <= 98
    pos = run(sig(), FakeHistory(STRIKES, prices), params={**PARAMS, "buffer_atr": 1.0})
    assert {l.side: l.strike for l in pos.legs}["sell"] == 98.0


def test_call_credit_mirror():
    prices = {("call", 110.0): 0.60, ("call", 111.0): 0.10, ("call", 112.0): 0.05}
    pos = run(sig("call_credit", direction="bear"), FakeHistory(STRIKES, prices))
    assert {l.side: l.strike for l in pos.legs} == {"sell": 110.0, "buy": 111.0}
    assert all(l.right == "call" for l in pos.legs)


def test_condor_max_loss_one_side():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10, ("call", 110.0): 0.50, ("call", 111.0): 0.10}
    pos = run(sig("iron_condor", direction="neutral"), FakeHistory(STRIKES, prices),
              fills=FillModel(0, 0, 0, 0.03))
    assert len(pos.legs) == 4 and pos.width == 1.0
    assert pos.entry_net == pytest.approx(0.90)
    assert pos.max_loss == pytest.approx((1.0 - 0.90) * 100)
    assert pos.entry_fees == pytest.approx(0.12)


def test_call_debit_targets_level_and_respects_cap():
    # close 105 -> long 105; target 108 -> short 108 (net 3.0-1.0=2.0 -> $200 > cap), pull in
    prices = {("call", 105.0): 1.20, ("call", 106.0): 0.80, ("call", 107.0): 0.60, ("call", 108.0): 0.40}
    pos = run(sig("call_debit"), FakeHistory(STRIKES, prices))
    # 108: 0.80 -> $80 > 75; 107: 0.60 -> $60 fits
    assert {l.side: l.strike for l in pos.legs} == {"buy": 105.0, "sell": 107.0}
    assert pos.entry_net == pytest.approx(0.60) and pos.max_loss == pytest.approx(60.0)
    assert pos.max_gain == pytest.approx((2.0 - 0.60) * 100)


def test_put_debit_mirror():
    prices = {("put", 105.0): 1.20, ("put", 104.0): 0.80, ("put", 103.0): 0.60, ("put", 102.0): 0.40}
    pos = run(sig("put_debit", direction="bear", target=102.0), FakeHistory(STRIKES, prices))
    assert {l.side: l.strike for l in pos.legs} == {"buy": 105.0, "sell": 103.0}


def test_debit_short_not_above_long_is_no_strike():
    prices = {("call", 105.0): 1.0}
    assert run(sig("call_debit", target=105.0), FakeHistory(STRIKES, prices)) == Skip("no_strike")


def test_entry_skipped_without_leg_bar():
    prices = {("put", 100.0): 0.60}  # long leg has no bar
    assert run(sig(), FakeHistory(STRIKES, prices)) == Skip("no_leg_bar")
    assert run(sig(), FakeHistory(STRIKES, {})) == Skip("no_leg_bar")


def test_credit_ge_width_rejected():
    prices = {("put", 100.0): 1.50, ("put", 99.0): 0.10}
    assert run(sig(), FakeHistory(STRIKES, prices)) == Skip("credit_ge_width")


def test_credit_too_low_and_over_cap():
    prices = {("put", 100.0): 0.15, ("put", 99.0): 0.10}
    assert run(sig(), FakeHistory(STRIKES, prices)) == Skip("credit_too_low")
    prices = {("put", 100.0): 0.30, ("put", 99.0): 0.0}  # net 0.30 w1 -> loss $70 fits
    assert isinstance(run(sig(), FakeHistory(STRIKES, prices)), Position)
    prices = {("put", 100.0): 0.20, ("put", 99.0): 0.01}  # net .19 -> loss $81 > 75
    assert run(sig(), FakeHistory(STRIKES, prices)) == Skip("over_cap")


def test_no_expiry():
    assert run(sig(), FakeHistory(STRIKES, {}, expiries=[date(2026, 6, 1)])) == Skip("no_expiry")


def test_earnings_blackout(tmp_path):
    cal = EarningsCalendar({"XYZ": [date(2026, 3, 20)]})
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}
    assert run(sig(), FakeHistory(STRIKES, prices), earnings=cal) == Skip("earnings_blackout")


def test_levels_converted_to_raw_across_split():
    strikes = list(range(950, 1051))
    prices = {("put", 1000.0): 0.60, ("put", 999.0): 0.10}
    pos = run(sig(invalid_below=95.0), FakeHistory(strikes, prices), factor=10.0, close=1050.0)
    assert {l.side: l.strike for l in pos.legs}["sell"] == 1000.0
    assert pos.invalid_below_raw == pytest.approx(950.0)


def test_fill_slippage_and_fees():
    f = FillModel()
    assert f.leg(1.00, "sell") == pytest.approx(0.95)
    assert f.leg(0.50, "buy") == pytest.approx(0.525)
    assert f.leg(0.10, "buy") == pytest.approx(0.12)
    assert f.leg(0.10, "buy", stale=True) == pytest.approx(0.17)
    assert f.leg(0.01, "sell") == 0.0
    assert f.fees(2) == pytest.approx(0.06)
    prices = {("put", 100.0): 1.00, ("put", 99.0): 0.50}
    pos = run(sig(), FakeHistory(STRIKES, prices), fills=f)
    assert pos.entry_net == pytest.approx(0.425)
    assert pos.entry_fees == pytest.approx(0.06)


def test_wider_width_beats_narrower_that_also_fits():
    prices = {("put", 100.0): 1.50, ("put", 99.0): 0.80, ("put", 98.0): 0.10}
    pos = run(sig(), FakeHistory(STRIKES, prices))
    assert pos.width == 2.0
    assert {l.side: l.strike for l in pos.legs}["buy"] == 98.0
    assert pos.entry_net == pytest.approx(1.40)
    assert pos.max_loss == pytest.approx(60.0)


def test_option_bars_batched_and_wing_bounded():
    strikes = list(range(1, 121))
    prices = {("put", float(k)): 0.05 for k in strikes}
    prices[("put", 100.0)] = 0.60
    prices[("put", 99.0)] = 0.10
    hist = FakeHistory(strikes, prices)
    pos = run(sig(), hist)
    assert pos.width == 1.0 and pos.max_loss == pytest.approx(50.0)
    assert len(hist.calls) <= 2
    assert max(len(c) for c in hist.calls) < 10  # wing bounded, not 100 symbols


def test_nonstandard_contracts_with_same_strike_are_ignored():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}
    hist = FakeHistory(STRIKES, prices)
    odd = Contract(occ("XYZ1", EXPIRY, "put", 100.0), "XYZ", EXPIRY, "put", 100.0)
    odd2 = Contract(occ("XYZ1", EXPIRY, "put", 99.0), "XYZ", EXPIRY, "put", 99.0)
    odd3 = Contract(occ("XYZA", EXPIRY, "put", 100.0), "XYZ", EXPIRY, "put", 100.0)
    hist.extra = {"put": [odd, odd2, odd3]}  # listed after the standard ones, would overwrite
    pos = run(sig(), hist)
    assert all(parse_occ(l.symbol)[0] == "XYZ" for l in pos.legs)
