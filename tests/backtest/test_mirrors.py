"""Option mirrors of passing stock setups: a call spread toward the stock target, and a
put credit spread sold well below the floor with no 2x money stop."""
from collections import Counter
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest

from desk.backtest import run as R
from desk.backtest.proof import KIND, structure_of
from desk.backtest.simulate import TradeResult
from desk.setups.candidates import Candidate, mirror_candidates
from desk.setups.signal import Signal

STOCK = Candidate("bb_lower", ("trend",), (("near_atr", 1.5),), "stock")


def test_mirror_candidates_per_stock_passer():
    out = mirror_candidates([STOCK])
    assert [c.vehicle for c in out] == ["call_spread", "put_wide", "put_wide"]
    assert all(c.setup == "bb_lower" and c.filters == ("trend",) for c in out)
    call, w1, w15 = (dict(c.params) for c in out)
    assert call == {"near_atr": 1.5, "dte": 30, "buffer_atr": 0}
    assert w1 == {"near_atr": 1.5, "dte": 38, "buffer_atr": 1.0}
    assert w15["buffer_atr"] == 1.5
    assert len({c.id for c in out} | {STOCK.id}) == 4


def test_mirror_candidates_ignore_non_stock():
    assert mirror_candidates([replace(STOCK, vehicle="option")]) == []


def test_mirror_structure_and_kind():
    assert structure_of("bb_lower", "call_spread") == "call_debit"
    assert structure_of("bb_lower", "put_wide") == "put_credit"
    assert KIND[structure_of("bb_lower", "call_spread")] == "debit"
    assert KIND[structure_of("bb_lower", "put_wide")] == "credit"


DAYS = pd.bdate_range("2024-03-01", periods=40)


def _sig(target=None):
    return Signal("XYZ", DAYS[5].date(), "bb_lower", "bull", "put_credit", floor=95.0,
                  ceiling=None, invalid_below=94.0, invalid_above=None, target=target,
                  atr=2.0, note="")


def _ctx(sig):
    df = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                       "volume": 1e6}, index=DAYS)
    ctx = R.Context(history=None, earnings=None, fills=None, exit_params={"stop_mult": 2.0},
                    feature_frames={"XYZ": df}, raw_frames={"XYZ": df},
                    factors={"XYZ": pd.Series(1.0, index=DAYS)})
    ctx.signals = lambda ticker, candidate: [sig]
    return ctx


def _capture(monkeypatch):
    seen = {}

    def fake_build(sig, entry, raw_df, history, factor, fills, params, equity, earnings):
        seen["sig"], seen["params"] = sig, params
        from desk.backtest.construct import Skip
        return Skip("captured")
    monkeypatch.setattr(R, "build", fake_build)
    return seen


def test_call_spread_targets_two_r_when_setup_has_no_target(monkeypatch):
    seen = _capture(monkeypatch)
    c = mirror_candidates([STOCK])[0]
    trades, skips = R.signal_level(c, ["XYZ"], date(2024, 1, 1), date(2024, 12, 31), _ctx(_sig()))
    s = seen["sig"]
    assert s.structure == "call_debit"
    # signal-day close 100, stop 94 -> 2R target = 100 + 2 * 6
    assert s.target == pytest.approx(112.0)
    assert skips == Counter(captured=1)


def test_call_spread_keeps_the_setups_own_target(monkeypatch):
    seen = _capture(monkeypatch)
    R.signal_level(mirror_candidates([STOCK])[0], ["XYZ"], date(2024, 1, 1), date(2024, 12, 31),
                   _ctx(_sig(target=104.0)))
    assert seen["sig"].target == 104.0


def test_put_wide_disables_the_money_stop(monkeypatch):
    from desk.backtest import construct
    seen = {}
    pos = object.__new__(construct.Position)
    object.__setattr__(pos, "expiry", DAYS[30].date())
    monkeypatch.setattr(R, "build", lambda *a, **k: pos)
    monkeypatch.setattr(R, "split_in_window", lambda *a: False)

    def fake_sim(p, history, raw_df, fills, exit_params):
        seen["exit"] = exit_params
        raise ValueError("stop here")
    monkeypatch.setattr(R, "simulate", fake_sim)
    w = mirror_candidates([STOCK])[1]
    R.signal_level(w, ["XYZ"], date(2024, 1, 1), date(2024, 12, 31), _ctx(_sig()))
    assert seen["exit"]["stop_mult"] == float("inf")


def test_put_wide_forces_a_put_credit_even_for_breakout_setups(monkeypatch):
    seen = _capture(monkeypatch)
    brk = Candidate("breakout_up", (), (("near_atr", 1.5),), "stock")
    w = mirror_candidates([brk])[1]
    sig = replace(_sig(target=110.0), setup="breakout_up", structure="call_debit")
    R.signal_level(w, ["XYZ"], date(2024, 1, 1), date(2024, 12, 31), _ctx(sig))
    assert seen["sig"].structure == "put_credit" and seen["params"]["buffer_atr"] == 1.0


def test_put_wide_without_floor_is_skipped(monkeypatch):
    _capture(monkeypatch)
    w = mirror_candidates([STOCK])[1]
    _, skips = R.signal_level(w, ["XYZ"], date(2024, 1, 1), date(2024, 12, 31),
                              _ctx(replace(_sig(), floor=None)))
    assert skips == Counter(no_floor=1)



def test_cup_handle_gets_no_put_wide_mirror():
    # cup_handle signals carry no floor, so a put sold below the floor can never trade
    cup = Candidate("cup_handle", (), (), "stock")
    assert [c.vehicle for c in mirror_candidates([cup])] == ["call_spread"]
