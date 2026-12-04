from datetime import date, datetime, timezone

from desk.books.market import DayTracker, atr, expected_move, realised_vol
from desk.books.model import DailyBar, Quote
from desk.books.schwab import ET, occ_schwab


def test_atr_gap():
    d = date(2026, 1, 1)
    bars = [DailyBar(d, 10, 11, 9, 10), DailyBar(d, 10, 12, 10, 11), DailyBar(d, 15, 16, 14, 15)]
    # TR2 = 2; TR3 = max(2, 5, 3) = 5
    assert atr(bars, 2) == 3.5
    assert atr(bars, 3) is None


def test_realised_vol_constant():
    assert realised_vol([100.0] * 12) == 0
    assert realised_vol([100.0] * 5) is None


def test_day_tracker():
    t = DayTracker()
    t.update(datetime(2026, 12, 3, 9, 29, 59, tzinfo=ET), 99)
    assert t.open is None
    t.update(datetime(2026, 12, 3, 9, 30, tzinfo=ET), 100)
    t.update(datetime(2026, 12, 3, 10, 0, tzinfo=ET), 102)
    t.update(datetime(2026, 12, 3, 11, 0, tzinfo=ET), 98)
    assert (t.open, t.high, t.low) == (100, 102, 98)
    assert t.high_at == datetime(2026, 12, 3, 10, 0, tzinfo=ET)
    assert t.low_at == datetime(2026, 12, 3, 11, 0, tzinfo=ET)


def _q(sym, ts, bid, ask):
    return Quote(sym, ts, bid, ask)


def test_expected_move():
    now = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
    exp = date(2026, 12, 4)
    c, p = occ_schwab("SPY", exp, "C", 600), occ_schwab("SPY", exp, "P", 600)
    qs = {c: _q(c, now, 2.0, 2.2), p: _q(p, now, 1.8, 2.0)}
    assert abs(expected_move(qs, 600.3, "SPY", exp, 1, now) - 4.0) < 1e-9
    old = datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)
    qs[p] = _q(p, old, 1.8, 2.0)
    assert expected_move(qs, 600.3, "SPY", exp, 1, now) is None
    assert expected_move({}, 600.3, "SPY", exp, 1, now) is None


def test_day_tracker_after_hours_ignored():
    t = DayTracker()
    t.update(datetime(2026, 12, 3, 10, 0, tzinfo=ET), 100)
    t.update(datetime(2026, 12, 3, 16, 30, tzinfo=ET), 150)
    assert t.high == 100


def test_day_tracker_new_day_reset_and_open_at():
    t = DayTracker()
    t.update(datetime(2026, 12, 3, 10, 0, tzinfo=ET), 100)
    ts = datetime(2026, 12, 4, 9, 31, tzinfo=ET)
    t.update(ts, 90)
    assert (t.open, t.high, t.low, t.open_at) == (90, 90, 90, ts)


def test_day_tracker_naive_raises():
    import pytest
    with pytest.raises(ValueError):
        DayTracker().update(datetime(2026, 12, 3, 10, 0), 100)


def test_expected_move_crossed_or_zero_mid():
    now = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
    exp = date(2026, 12, 4)
    c, p = occ_schwab("SPY", exp, "C", 600), occ_schwab("SPY", exp, "P", 600)
    assert expected_move({c: _q(c, now, 2.2, 2.0), p: _q(p, now, 1.8, 2.0)}, 600, "SPY", exp, 1, now) is None
    assert expected_move({c: _q(c, now, 0, 0), p: _q(p, now, 1.8, 2.0)}, 600, "SPY", exp, 1, now) is None


def test_day_tracker_ignores_a_previous_day_print_seen_at_the_open():
    # C1: an index row stamped with the previous session's time never becomes today's open
    t = DayTracker()
    t.update(datetime(2026, 12, 2, 16, 15, tzinfo=ET), 735)
    t.update(datetime(2026, 12, 3, 9, 30, 3, tzinfo=ET), 740)
    t.update(datetime(2026, 12, 3, 9, 31, tzinfo=ET), 741)
    assert (t.open, t.low, t.high) == (740, 740, 741)
    assert t.open_at == datetime(2026, 12, 3, 9, 30, 3, tzinfo=ET)
