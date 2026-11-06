from datetime import date

import pandas as pd
import pytest

from desk.backtest.construct import Skip
from desk.backtest.stock import SLIPPAGE, StockPosition, build_stock, simulate_stock
from desk.setups.signal import Signal

ENTRY = date(2026, 3, 2)


def frame(closes, entry_close=100.0):
    idx = pd.bdate_range(ENTRY, periods=len(closes) + 1)
    return pd.DataFrame({"close": [entry_close] + list(closes)}, index=idx)


def factor_for(df, f=1.0):
    return pd.Series(f, index=df.index)


def sig(**kw):
    base = dict(ticker="XYZ", day=ENTRY, setup="s", direction="bull", structure="call_debit",
                floor=None, ceiling=None, invalid_below=95.0, invalid_above=None,
                target=120.0, atr=2.0, note="")
    base.update(kw)
    return Signal(**base)


def pos(**kw):
    base = dict(ticker="XYZ", candidate_id="c", entry_day=ENTRY, entry_price=100.0, stop=95.0,
                target=110.0, qty=10)
    base.update(kw)
    return StockPosition(**base)


def test_stock_qty_from_risk_and_cash_cap():
    df = frame([100.0])
    p = build_stock(sig(), ENTRY, df, factor_for(df), equity=25_000.0)
    assert p.entry_price == pytest.approx(100.05)
    assert p.qty == int(1250 // 5.05)  # 247 by risk, 249 by cash
    p = build_stock(sig(invalid_below=99.0), ENTRY, df, factor_for(df), equity=25_000.0)
    assert p.qty == 249  # risk allows 1250/1.05 = 1190; cash 25000/100.05 binds
    assert build_stock(sig(), ENTRY, df, factor_for(df), equity=90.0) == Skip("over_cap")
    assert build_stock(sig(invalid_below=None), ENTRY, df, factor_for(df)) == Skip("no_stop")
    assert build_stock(sig(invalid_below=101.0), ENTRY, df, factor_for(df)) == Skip("no_stop")


def test_stock_2r_target_when_setup_has_none():
    df = frame([100.0])
    p = build_stock(sig(target=None), ENTRY, df, factor_for(df))
    assert p.target == pytest.approx(100.05 + 2 * 5.05)


def test_stock_levels_converted_to_raw():
    df = frame([100.0])
    p = build_stock(sig(invalid_below=47.5, target=60.0), ENTRY, df, factor_for(df, 2.0))
    assert (p.stop, p.target) == (95.0, 120.0)


def test_stock_earnings_blackout():
    from desk.backtest.calendar import EarningsCalendar
    df = frame([100.0] * 40)
    near = EarningsCalendar({"XYZ": [df.index[30].date()]})
    far = EarningsCalendar({"XYZ": [df.index[31].date()]})
    assert build_stock(sig(), ENTRY, df, factor_for(df), earnings=near) == Skip("earnings_blackout")
    assert isinstance(build_stock(sig(), ENTRY, df, factor_for(df), earnings=far), StockPosition)


def test_stock_stop_exit():
    df = frame([98.0, 94.0, 120.0])
    r = simulate_stock(pos(), df)
    assert (r.exit_reason, r.exit_day) == ("stop", df.index[2].date())
    assert r.pnl == pytest.approx((94.0 * 0.9995 - 100.0) * 10)
    assert r.marks[0] == (df.index[1].date(), -20.0)
    assert (r.qty, r.unit_max_loss, r.max_loss, r.unit_cost) == (10, 5.0, 50.0, 100.0)
    assert (r.structure, r.direction, r.exit_stale) == ("stock_long", "bull", False)


def test_stock_target_exit():
    df = frame([105.0, 111.0, 90.0])
    r = simulate_stock(pos(), df)
    assert (r.exit_reason, r.exit_day) == ("target", df.index[2].date())
    assert r.pnl == pytest.approx((111.0 * 0.9995 - 100.0) * 10)


def test_stock_time_exit_30_days():
    df = frame([102.0] * 40)
    r = simulate_stock(pos(), df)
    assert (r.exit_reason, r.exit_day) == ("time_exit", df.index[30].date())
    assert len(r.marks) == 30


def test_stock_data_end():
    df = frame([102.0] * 5)
    r = simulate_stock(pos(), df)
    assert (r.exit_reason, r.exit_day) == ("data_end", df.index[5].date())


def test_stock_gap_below_stop_realises_full_loss():
    df = frame([80.0])
    r = simulate_stock(pos(), df)
    assert r.exit_reason == "stop"
    assert r.pnl == pytest.approx((80.0 * 0.9995 - 100.0) * 10)
    assert r.pnl < -r.max_loss


def test_stock_stop_too_tight_against_raw_atr():
    df = frame([100.0])
    # entry 100.05; atr_raw = 2.0 x factor. Factor 1: 0.25 x 2 = 0.5.
    assert build_stock(sig(invalid_below=99.6), ENTRY, df, factor_for(df)) == Skip("stop_too_tight")
    assert isinstance(build_stock(sig(invalid_below=99.5), ENTRY, df, factor_for(df)), StockPosition)
    # Factor 2: atr_raw 4 -> 1.0 minimum. Stop 49.6 adjusted = 99.2 raw: 0.85 away, too tight.
    assert build_stock(sig(invalid_below=49.6, target=60.0), ENTRY, df,
                       factor_for(df, 2.0)) == Skip("stop_too_tight")
    assert isinstance(build_stock(sig(invalid_below=49.5, target=60.0), ENTRY, df,
                                  factor_for(df, 2.0)), StockPosition)


def test_stock_target_at_or_below_entry_skipped():
    df = frame([100.0])
    at_entry = 100.0 * (1 + SLIPPAGE)  # exactly the slipped entry price
    assert build_stock(sig(target=at_entry), ENTRY, df, factor_for(df)) == Skip("target_le_entry")
    assert build_stock(sig(target=99.0), ENTRY, df, factor_for(df)) == Skip("target_le_entry")
    assert isinstance(build_stock(sig(target=100.2), ENTRY, df, factor_for(df)), StockPosition)
