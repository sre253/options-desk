from datetime import date

import pandas as pd
import pytest

from desk.backtest.calendar import EarningsCalendar, split_factor, to_raw


def calendar(tmp_path, rows: str) -> EarningsCalendar:
    path = tmp_path / "earnings.csv"
    path.write_text("symbol,date\n" + rows)
    return EarningsCalendar.from_csv(str(path))


def test_blackout_window_and_min_7_days(tmp_path):
    cal = calendar(tmp_path, "AAPL,2026-03-07\nMSFT,2026-03-20\nNVDA,2026-03-01\n")

    # Earnings inside the entry..until range: blocked.
    assert cal.blocks("AAPL", date(2026, 3, 1), date(2026, 3, 2))
    # Earnings after `until` but inside the 7-day minimum window: blocked.
    assert cal.blocks("AAPL", date(2026, 3, 1), date(2026, 3, 1))
    # Earnings after entry + 7 days and after `until`: not blocked.
    assert not cal.blocks("MSFT", date(2026, 3, 1), date(2026, 3, 2))
    # Longer `until` extends the window past the 7-day minimum.
    assert cal.blocks("MSFT", date(2026, 3, 1), date(2026, 3, 20))
    # Earnings before entry: not blocked.
    assert not cal.blocks("NVDA", date(2026, 3, 2), date(2026, 3, 9))
    # Earnings on the entry day itself: blocked.
    assert cal.blocks("NVDA", date(2026, 3, 1), date(2026, 3, 1))


def test_etf_never_blocked(tmp_path):
    cal = calendar(tmp_path, "SPY,2026-03-02\n")

    assert not cal.blocks("SPY", date(2026, 3, 1), date(2026, 3, 30))
    assert not cal.blocks("QQQ", date(2026, 3, 1), date(2026, 3, 30))


def test_unknown_stock_blocked(tmp_path):
    cal = calendar(tmp_path, "AAPL,2026-03-07\n")

    assert not cal.has("ZZZZ")
    assert cal.blocks("ZZZZ", date(2026, 3, 1), date(2026, 3, 2))
    assert cal.has("AAPL")


def test_split_factor_10_for_1():
    idx = pd.DatetimeIndex(["2026-03-02", "2026-03-03", "2026-03-04"])
    # 10-for-1 split effective 2026-03-04: adjusted close is flat, raw drops 10x.
    adj = pd.DataFrame({"close": [100.0, 100.0, 100.0]}, index=idx)
    raw = pd.DataFrame({"close": [1000.0, 1000.0, 100.0]}, index=idx)

    factor = split_factor(adj, raw)

    assert factor.loc[pd.Timestamp("2026-03-02")] == pytest.approx(10.0)
    assert factor.loc[pd.Timestamp("2026-03-03")] == pytest.approx(10.0)
    assert factor.loc[pd.Timestamp("2026-03-04")] == pytest.approx(1.0)
    # Adjusted level 95 on the pre-split day maps to raw strike 950.
    assert to_raw(95.0, factor, date(2026, 3, 2)) == pytest.approx(950.0)
    assert to_raw(95.0, factor, date(2026, 3, 4)) == pytest.approx(95.0)


def test_to_raw_missing_day_raises(tmp_path):
    idx = pd.DatetimeIndex(["2026-03-02"])
    factor = split_factor(
        pd.DataFrame({"close": [100.0]}, index=idx),
        pd.DataFrame({"close": [100.0]}, index=idx),
    )

    with pytest.raises(KeyError):
        to_raw(95.0, factor, date(2026, 3, 3))
