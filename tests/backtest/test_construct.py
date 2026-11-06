from datetime import date, timedelta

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
        self.volume = 1_000.0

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
            out[sym] = (pd.DataFrame({"close": [px], "volume": [self.volume]}, index=[TS])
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


def test_put_credit_short_below_floor_and_one_atr_long():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10, ("put", 98.0): 0.05, ("put", 97.0): 0.04}
    pos = run(sig(atr=1.0), FakeHistory(STRIKES, prices))
    assert isinstance(pos, Position)
    sides = {leg.side: leg.strike for leg in pos.legs}
    assert sides == {"sell": 100.0, "buy": 99.0}
    assert pos.width == 1.0 and pos.max_loss == pytest.approx(50.0)
    assert pos.max_gain == pytest.approx(50.0) and pos.candidate_id == "c1"
    assert pos.expiry == EXPIRY and pos.invalid_below_raw == 95.0 and pos.target_raw == 108.0


def test_credit_long_strike_nearest_one_atr():
    prices = {("put", 100.0): 1.00, ("put", 98.0): 0.20, ("put", 97.0): 0.10}
    pos = run(sig(atr=2.0), FakeHistory(STRIKES, prices))  # 2 away is exact
    assert {l.side: l.strike for l in pos.legs}["buy"] == 98.0 and pos.width == 2.0
    # atr 2.4 -> nearest listed is 2 away; 2.5 ties 2 vs 3 -> narrower
    pos = run(sig(atr=2.4), FakeHistory(STRIKES, prices))
    assert pos.width == 2.0
    pos = run(sig(atr=2.5), FakeHistory(STRIKES, prices))
    assert pos.width == 2.0
    # tiny ATR still needs at least one strike away
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}
    assert run(sig(atr=0.1), FakeHistory(STRIKES, prices)).width == 1.0
    # 5-wide grid: atr 4 -> 5-wide strike
    grid = list(range(50, 151, 5))
    prices = {("put", 100.0): 3.0, ("put", 95.0): 1.0, ("put", 90.0): 0.5}
    pos = run(sig(atr=4.0), FakeHistory(grid, prices))
    assert pos.width == 5.0


def test_qty_fills_five_percent():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}  # max_loss $50 per unit
    pos = run(sig(atr=1.0), FakeHistory(STRIKES, prices), equity=25_000.0)
    assert pos.qty == 25 and pos.max_loss == pytest.approx(50.0)  # 1250 / 50
    pos = run(sig(atr=1.0), FakeHistory(STRIKES, prices), equity=2_000.0)
    assert pos.qty == 2  # 100 / 50 -> exactly 2


def test_qty_capped_by_leg_volume():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}  # cap alone would give 25
    hist = FakeHistory(STRIKES, prices)
    hist.volume = 7.0
    pos = run(sig(atr=1.0), hist, equity=25_000.0)
    assert pos.qty == 7 and pos.max_qty == 7
    hist.volume = 40.0  # cap binds: qty 25, liquidity cap still recorded
    pos = run(sig(atr=1.0), hist, equity=25_000.0)
    assert (pos.qty, pos.max_qty) == (25, 40)
    hist.volume = 0.0
    assert run(sig(atr=1.0), hist, equity=25_000.0) == Skip("over_cap")


def test_over_cap_when_one_unit_exceeds_limit():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}  # $50 per unit
    assert run(sig(atr=1.0), FakeHistory(STRIKES, prices), equity=800.0) == Skip("over_cap")
    assert isinstance(run(sig(atr=1.0), FakeHistory(STRIKES, prices), equity=1_000.0), Position)


def test_buffer_moves_short_strike_down():
    prices = {("put", 98.0): 0.60, ("put", 96.0): 0.10}
    # buffer = 1.0 * atr 2.0 * factor 1 = 2 -> short <= 98
    pos = run(sig(), FakeHistory(STRIKES, prices), params={**PARAMS, "buffer_atr": 1.0})
    assert {l.side: l.strike for l in pos.legs}["sell"] == 98.0


def test_call_credit_mirror():
    prices = {("call", 110.0): 0.60, ("call", 112.0): 0.10}
    pos = run(sig("call_credit", direction="bear"), FakeHistory(STRIKES, prices))
    assert {l.side: l.strike for l in pos.legs} == {"sell": 110.0, "buy": 112.0}
    assert all(l.right == "call" for l in pos.legs)


def test_condor_max_loss_one_side():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10, ("call", 110.0): 0.50, ("call", 111.0): 0.10}
    pos = run(sig("iron_condor", direction="neutral", atr=1.0), FakeHistory(STRIKES, prices),
              fills=FillModel(0, 0, 0, 0.03))
    assert len(pos.legs) == 4 and pos.width == 1.0
    assert pos.entry_net == pytest.approx(0.90)
    assert pos.max_loss == pytest.approx((1.0 - 0.90) * 100)
    assert pos.entry_fees == pytest.approx(0.12)


def test_condor_max_loss_uses_wider_side():
    grid = [90, 95, 98, 100, 110, 112, 115, 120]
    prices = {("put", 100.0): 0.60, ("put", 98.0): 0.10, ("call", 110.0): 0.50, ("call", 112.0): 0.10}
    pos = run(sig("iron_condor", direction="neutral", atr=2.0), FakeHistory(grid, prices))
    assert pos.width == 2.0 and pos.entry_net == pytest.approx(0.90)
    grid = [90, 99, 100, 110, 113, 120]  # put wing 1 wide, call wing 3 wide (atr 2 -> nearest 113)
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10, ("call", 110.0): 0.50, ("call", 113.0): 0.10}
    pos = run(sig("iron_condor", direction="neutral", atr=2.0), FakeHistory(grid, prices))
    assert pos.width == 3.0 and pos.entry_net == pytest.approx(0.90)
    assert pos.max_loss == pytest.approx((3.0 - 0.90) * 100)
    assert pos.qty == 5  # 1250 / 210


def test_call_debit_short_at_target_not_shrunk():
    prices = {("call", 105.0): 1.20, ("call", 108.0): 0.40}
    pos = run(sig("call_debit"), FakeHistory(STRIKES, prices))
    assert {l.side: l.strike for l in pos.legs} == {"buy": 105.0, "sell": 108.0}
    assert pos.entry_net == pytest.approx(0.80) and pos.max_loss == pytest.approx(80.0)
    assert pos.max_gain == pytest.approx((3.0 - 0.80) * 100) and pos.qty == 15


def test_debit_short_at_target_not_shrunk():
    # a $2.00 debit used to be pulled in under the $75 cap; now it stands and qty follows the cap
    prices = {("call", 105.0): 3.0, ("call", 108.0): 1.0}
    pos = run(sig("call_debit"), FakeHistory(STRIKES, prices), equity=25_000.0)
    assert {l.side: l.strike for l in pos.legs} == {"buy": 105.0, "sell": 108.0}
    assert pos.max_loss == pytest.approx(200.0) and pos.qty == 6


def test_put_debit_mirror():
    prices = {("put", 105.0): 1.20, ("put", 102.0): 0.40}
    pos = run(sig("put_debit", direction="bear", target=102.0), FakeHistory(STRIKES, prices))
    assert {l.side: l.strike for l in pos.legs} == {"buy": 105.0, "sell": 102.0}


def test_debit_short_not_above_long_is_no_strike():
    prices = {("call", 105.0): 1.0}
    assert run(sig("call_debit", target=105.0), FakeHistory(STRIKES, prices)) == Skip("no_strike")


def test_entry_skipped_without_leg_bar():
    prices = {("put", 100.0): 0.60}  # long leg has no bar
    assert run(sig(), FakeHistory(STRIKES, prices)) == Skip("no_leg_bar")
    assert run(sig(), FakeHistory(STRIKES, {})) == Skip("no_leg_bar")


def test_credit_ge_width_rejected():
    prices = {("put", 100.0): 1.50, ("put", 99.0): 0.10}
    assert run(sig(atr=1.0), FakeHistory(STRIKES, prices)) == Skip("credit_ge_width")


def test_credit_too_low_and_over_cap():
    one = sig(atr=1.0)
    prices = {("put", 100.0): 0.15, ("put", 99.0): 0.10}
    assert run(one, FakeHistory(STRIKES, prices)) == Skip("credit_too_low")
    prices = {("put", 100.0): 0.30, ("put", 99.0): 0.0}  # net 0.30 w1 -> loss $70
    assert isinstance(run(one, FakeHistory(STRIKES, prices), equity=1_400.0), Position)
    assert run(one, FakeHistory(STRIKES, prices), equity=1_000.0) == Skip("over_cap")  # limit $50


def test_no_expiry():
    assert run(sig(), FakeHistory(STRIKES, {}, expiries=[date(2026, 6, 1)])) == Skip("no_expiry")


def test_earnings_blackout(tmp_path):
    cal = EarningsCalendar({"XYZ": [date(2026, 3, 20)]})
    prices = {("put", 100.0): 0.60, ("put", 98.0): 0.10}
    assert run(sig(), FakeHistory(STRIKES, prices), earnings=cal) == Skip("earnings_blackout")


def test_levels_converted_to_raw_across_split():
    strikes = list(range(950, 1051))
    prices = {("put", 1000.0): 0.60, ("put", 980.0): 0.10}  # atr 2.0 * factor 10 = 20 raw
    pos = run(sig(invalid_below=95.0), FakeHistory(strikes, prices), factor=10.0, close=1050.0,
              equity=100_000.0)
    assert {l.side: l.strike for l in pos.legs}["sell"] == 1000.0
    assert pos.invalid_below_raw == pytest.approx(950.0) and pos.width == 20.0


def test_fill_slippage_and_fees():
    f = FillModel()
    assert f.leg(1.00, "sell") == pytest.approx(0.95)
    assert f.leg(0.50, "buy") == pytest.approx(0.525)
    assert f.leg(0.10, "buy") == pytest.approx(0.12)
    assert f.leg(0.10, "buy", stale=True) == pytest.approx(0.17)
    assert f.leg(0.01, "sell") == 0.0
    assert f.fees(2) == pytest.approx(0.06)
    prices = {("put", 100.0): 1.00, ("put", 99.0): 0.50}
    pos = run(sig(atr=1.0), FakeHistory(STRIKES, prices), fills=f)
    assert pos.entry_net == pytest.approx(0.425)
    assert pos.entry_fees == pytest.approx(0.06)


def test_option_bars_batched_and_wing_bounded():
    strikes = list(range(1, 121))
    prices = {("put", float(k)): 0.05 for k in strikes}
    prices[("put", 100.0)] = 0.60
    prices[("put", 99.0)] = 0.10
    hist = FakeHistory(strikes, prices)
    pos = run(sig(atr=1.0), hist)
    assert pos.width == 1.0 and pos.max_loss == pytest.approx(50.0)
    assert len(hist.calls) <= 2
    assert max(len(c) for c in hist.calls) < 10  # only the candidate long is priced


def test_nonstandard_contracts_with_same_strike_are_ignored():
    prices = {("put", 100.0): 0.60, ("put", 99.0): 0.10}
    hist = FakeHistory(STRIKES, prices)
    odd = Contract(occ("XYZ1", EXPIRY, "put", 100.0), "XYZ", EXPIRY, "put", 100.0)
    odd2 = Contract(occ("XYZ1", EXPIRY, "put", 99.0), "XYZ", EXPIRY, "put", 99.0)
    odd3 = Contract(occ("XYZA", EXPIRY, "put", 100.0), "XYZ", EXPIRY, "put", 100.0)
    hist.extra = {"put": [odd, odd2, odd3]}  # listed after the standard ones, would overwrite
    pos = run(sig(atr=1.0), hist)
    assert all(parse_occ(l.symbol)[0] == "XYZ" for l in pos.legs)


def test_entry_before_option_history_skips_without_history_calls():
    # Alpaca has no option bars before 2024; builds there can only ever skip, so they must not
    # spend API calls (they ran for every 2023 de-dup warm-up detection).
    from desk.backtest.construct import OPTION_HISTORY_START

    class Exploding:
        def __getattr__(self, name):
            raise AssertionError(f"history.{name} called for a pre-2024 entry")

    early = OPTION_HISTORY_START - timedelta(days=1)
    out = build(sig(day=early - timedelta(days=1)), early, pd.DataFrame(), Exploding(),
                pd.Series(dtype=float), FillModel(), {"dte": 38, "buffer_atr": 0.0})
    assert out == Skip("no_option_history")
    assert OPTION_HISTORY_START == date(2024, 1, 1)


class QuoteHistory(FakeHistory):
    """FakeHistory whose frames carry closing bid/ask/sizes (ThetaData-style)."""

    def __init__(self, strikes, quotes, **kw):
        super().__init__(strikes, {k: q[0] for k, q in quotes.items()}, **kw)
        self._quotes = quotes  # {(right, strike): (close, bid, ask, volume, bid_size, ask_size)}

    def option_bars(self, symbols, start, end):
        self.calls.append(list(symbols))
        out = {}
        for sym in symbols:
            _, _, cp, k = parse_occ(sym)
            q = self._quotes.get((cp, k))
            cols = ("close", "bid", "ask", "volume", "bid_size", "ask_size")
            out[sym] = (pd.DataFrame({c: [v] for c, v in zip(cols, q)}, index=[TS])
                        if q is not None else pd.DataFrame({c: [] for c in cols}))
        return out


def test_credit_spread_fills_at_bid_and_ask_when_quoted():
    # short 100P bid 1.48 / ask 1.52; long 99P bid 0.78 / ask 0.82 -> net = 1.48 - 0.82
    h = QuoteHistory([95, 96, 97, 98, 99, 100, 101],
                     {("put", 100.0): (1.50, 1.48, 1.52, 50, 20, 20),
                      ("put", 99.0): (0.80, 0.78, 0.82, 50, 20, 20)})
    pos = run(sig(atr=1.0), h, fills=FillModel(fee_per_contract=0.0))
    assert isinstance(pos, Position), pos
    assert pos.entry_net == pytest.approx(1.48 - 0.82)


def test_quoted_size_counts_as_liquidity_when_nothing_traded():
    # zero volume but 7 contracts quoted on each side -> qty capped at 7, not skipped
    h = QuoteHistory([95, 96, 97, 98, 99, 100, 101],
                     {("put", 100.0): (1.50, 1.48, 1.52, 0, 7, 9),
                      ("put", 99.0): (0.80, 0.78, 0.82, 0, 9, 7)})
    pos = run(sig(atr=1.0), h, fills=FillModel(fee_per_contract=0.0))
    assert isinstance(pos, Position) and pos.qty == 7 and pos.max_qty == 7


def test_monthly_expiry_preferred_over_a_closer_short_dated_one():
    # 38 DTE from 2026-03-03 is 2026-04-10; 2026-04-07 (Tue) is closer, 2026-04-17 is the 3rd Friday
    h = FakeHistory(STRIKES, {("put", 100.0): 1.5, ("put", 99.0): 0.8},
                    expiries=(date(2026, 4, 7), date(2026, 4, 17)))
    pos = run(sig(atr=1.0), h, params={**PARAMS, "dte": 38})
    assert isinstance(pos, Position) and pos.expiry == date(2026, 4, 17)


def test_falls_back_to_the_next_expiry_when_the_first_has_no_quotes():
    class TwoExpiry(FakeHistory):
        def option_bars(self, symbols, start, end):  # nothing quoted for the monthly yet
            out = super().option_bars(symbols, start, end)
            return {s: (df.iloc[0:0] if "260417" in s else df) for s, df in out.items()}
    h = TwoExpiry(STRIKES, {("put", 100.0): 1.5, ("put", 99.0): 0.8},
                  expiries=(date(2026, 4, 7), date(2026, 4, 17)))
    pos = run(sig(atr=1.0), h, params={**PARAMS, "dte": 38})
    assert isinstance(pos, Position) and pos.expiry == date(2026, 4, 7)


def test_short_strike_not_yet_listed_moves_further_out():
    # floor 100 -> short 100P, but 100P had no quote that day (added later): use 99P, wing 98P
    h = FakeHistory(STRIKES, {("put", 99.0): 1.5, ("put", 98.0): 0.8})
    pos = run(sig(atr=1.0), h)
    assert isinstance(pos, Position), pos
    assert [l.strike for l in pos.legs] == [99.0, 98.0]


def test_wing_not_yet_listed_uses_the_next_closest():
    # short 100P; 1-ATR wing 99P unquoted -> next closest 98P
    h = FakeHistory(STRIKES, {("put", 100.0): 1.5, ("put", 98.0): 0.6})
    pos = run(sig(atr=1.0), h)
    assert isinstance(pos, Position), pos
    assert [l.strike for l in pos.legs] == [100.0, 98.0]


def test_quoted_size_alone_caps_qty_even_when_volume_is_larger():
    h = QuoteHistory([95, 96, 97, 98, 99, 100, 101],
                     {("put", 100.0): (1.50, 1.48, 1.52, 500, 7, 9),
                      ("put", 99.0): (0.80, 0.78, 0.82, 500, 9, 7)})
    pos = run(sig(atr=1.0), h, fills=FillModel(fee_per_contract=0.0))
    assert isinstance(pos, Position) and pos.qty == 7


def test_holiday_thursday_counts_as_the_monthly():
    from desk.backtest.construct import _expiry_candidates
    class H:  # Good Friday 2025-04-18: the April monthly expires Thursday 2025-04-17
        def expiries(self, u, s, e):
            return [d for d in (date(2025, 4, 11), date(2025, 4, 17), date(2025, 4, 25)) if s <= d <= e]
    assert _expiry_candidates(H(), "SPY", date(2025, 3, 6), 38)[0] == date(2025, 4, 17)
